# Live call transcriber: two audio streams (me = mic, them = system audio) -> speech segments -> local Parakeet -> transcript.jsonl; it watches both streams and repairs the capture when one breaks.
import argparse
import difflib
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

SR = 16000
FRAME = 320  # 20 ms
ROOT = Path(__file__).resolve().parent.parent
CFG_PATH = Path(os.environ.get("LIVE_CALL_CONFIG") or ROOT / "config.json")
CFG = json.loads(CFG_PATH.read_text()) if CFG_PATH.exists() else {}
TAP = Path(CFG.get("capture_bin") or ROOT / "mac-automation" / "build" / "call-audio-tap")
APP = Path(CFG.get("capture_app") or ROOT / "mac-automation" / "build" / "LiveCallCapture.app")
MODEL = CFG.get("parakeet_model", "mlx-community/parakeet-tdt-0.6b-v3")
HEALTH = {}  # per stream: wall time of the last frame, consecutive 10-second windows at a wrong rate


def log(msg):
    print(f"[transcriber {datetime.now():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)


class Segmenter:
    """Energy VAD with an adaptive noise floor; times come from the wall clock, so a restarted stream keeps the right time."""

    def __init__(self, speaker, out_q, t0):
        self.speaker, self.out_q, self.t0 = speaker, out_q, t0
        self.floor_db = -60.0
        self.buf = []
        self.pre = []
        self.in_speech = False
        self.silence = 0
        self.start_wall = 0.0

    def feed(self, frame, wall):
        rms = float(np.sqrt(np.mean((frame.astype(np.float64) / 32768.0) ** 2)) + 1e-9)  # dBFS, not raw int16
        db = 20 * np.log10(rms)
        thr = max(-48.0, self.floor_db + 12.0)
        voiced = db > thr
        if not self.in_speech:
            self.floor_db = 0.995 * self.floor_db + 0.005 * db if db < thr else self.floor_db
            self.pre = (self.pre + [(frame, wall)])[-15:]  # 300 ms pre-roll
            if voiced:
                self.in_speech, self.silence = True, 0
                self.buf = [f for f, _ in self.pre]
                self.start_wall = self.pre[0][1] - FRAME / SR
            return
        self.buf.append(frame)
        self.silence = 0 if voiced else self.silence + 1
        dur = len(self.buf) * FRAME / SR
        need = 35 if dur < 4 else 15  # 700 ms, then 300 ms after 4 s
        if self.silence >= need or dur >= 10.0:
            self.flush()

    def flush(self):
        if not self.in_speech:
            return
        voiced_s = (len(self.buf) - self.silence) * FRAME / SR
        if voiced_s >= 0.4:
            audio = np.concatenate(self.buf).astype(np.float32) / 32768.0
            t_start = self.start_wall - self.t0
            self.out_q.put((self.speaker, t_start, t_start + len(audio) / SR, audio, time.time()))
        self.in_speech, self.buf, self.pre, self.silence = False, [], [], 0


def read_stream(path_or_fifo, seg, stop, pace_t0=None):
    """Reads s16le 16 kHz mono; for a WAV file (simulation) paces it in real time from pace_t0."""
    p = str(path_or_fifo)
    if p.endswith(".wav"):
        with wave.open(p) as w:
            assert w.getframerate() == SR and w.getnchannels() == 1 and w.getsampwidth() == 2, "need 16 kHz mono s16 wav"
            data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        for i in range(0, len(data) - FRAME, FRAME):
            if stop.is_set():
                break
            due = pace_t0 + (i + FRAME) / SR
            delay = due - time.time()
            if delay > 0:
                time.sleep(delay)
            seg.feed(data[i : i + FRAME], time.time())
        seg.flush()
        return
    # Every 10 s of audio logs the peak and the real rate: exact digital zero = macOS denies the permission; a wrong rate = the device changed format under the capture.
    h = HEALTH.setdefault(seg.speaker, {"bad": 0, "last": time.time()})
    peak, n, win = 0, 0, None
    with open(p, "rb") as f:
        while not stop.is_set():
            b = f.read(FRAME * 2)
            if len(b) < FRAME * 2:
                break
            wall = time.time()
            win = win or wall
            fr = np.frombuffer(b, dtype="<i2")
            peak = max(peak, int(np.abs(fr.astype(np.int32)).max()))
            n += 1
            h["last"] = wall
            if n == 500:
                rate = n * FRAME / max(wall - win, 1e-3)
                off = abs(rate - SR) / SR > 0.2
                h["bad"] = h["bad"] + 1 if off else 0
                db = 20 * np.log10(peak / 32768) if peak else float("-inf")
                log(f"level {seg.speaker}: peak {db:.0f} dBFS, {rate:.0f} samples/s"
                    + ("  <- DIGITAL SILENCE: permission denied?" if peak == 0 else "") + ("  <- WRONG RATE" if off else ""))
                peak, n, win = 0, 0, wall
            seg.feed(fr, wall)
    seg.flush()


class Writer:
    """Appends transcript lines; holds mic lines 2.5 s to drop speaker bleed (their voice caught by my mic)."""

    def __init__(self, session_dir, names):
        self.jsonl = open(session_dir / "transcript.jsonl", "a", buffering=1)
        self.md = open(session_dir / "transcript.md", "a", buffering=1)
        self.names = names
        self.recent_them = []
        self.pending_me = []
        self.lock = threading.Lock()

    def add(self, item):
        with self.lock:
            if item["speaker"] == "them":
                self.recent_them = [x for x in self.recent_them if x["t_end"] > item["t_start"] - 20] + [item]
                self._emit(item)
            else:
                self.pending_me.append(item)
            self.tick()

    def tick(self):
        now = time.time()
        keep = []
        for m in self.pending_me:
            if now - m["_at"] < 2.5:
                keep.append(m)
                continue
            bleed = any(
                abs(t["t_start"] - m["t_start"]) < 4 and difflib.SequenceMatcher(None, t["text"].lower(), m["text"].lower()).ratio() > 0.6
                for t in self.recent_them
            )
            if bleed:
                log(f"dropped mic bleed: {m['text'][:60]}")
            else:
                self._emit(m)
        self.pending_me = keep

    def system(self, text):
        """A technical notice for the live analyst, as a transcript line from 'System'."""
        t = round(time.time() - (CLOCK["t0"] or time.time()), 2)
        with self.lock:
            self._emit({"t_start": t, "t_end": t, "speaker": "system", "text": text, "clock": datetime.now().strftime("%H:%M:%S")})
        log(f"system line: {text}")

    def _emit(self, item):
        out = {k: v for k, v in item.items() if not k.startswith("_")}
        out["who"] = self.names.get(item["speaker"], "System")
        self.jsonl.write(json.dumps(out, ensure_ascii=False) + "\n")  # the contract read by feed.py and call_watch.py: clock, who, text, speaker, t_end, wall_end
        self.md.write(f"- [{out['clock']}] **{out['who']}**: {out['text']}\n")


CLOCK = {"t0": None}  # wall time of transcript second 0, set once the model is warm
ready_flag = threading.Event()


def asr_worker(in_q, writer, stop):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    import mlx.core as mx
    from parakeet_mlx import from_pretrained
    from parakeet_mlx.audio import get_logmel

    mx.set_cache_limit(512 * 1024 * 1024)
    t = time.time()
    model = from_pretrained(MODEL)
    log(f"model loaded in {time.time() - t:.1f}s")
    # get_logmel needs float32 input (it views the complex STFT as float pairs)
    model.generate(get_logmel(mx.array(np.random.default_rng(0).normal(0, 0.01, SR).astype(np.float32)), model.preprocessor_config))  # warm-up
    ready_flag.set()
    while not (stop.is_set() and in_q.empty()):
        try:
            speaker, t_start, t_end, audio, closed_at = in_q.get(timeout=0.5)
        except queue.Empty:
            writer.tick()
            continue
        a = time.time()
        res = model.generate(get_logmel(mx.array(audio), model.preprocessor_config))[0]
        text = res.text.strip()
        if not text:
            continue
        done = time.time()
        t0_wall = CLOCK["t0"]
        writer.add({
            "t_start": round(t_start, 2), "t_end": round(t_end, 2), "speaker": speaker, "text": text,
            "clock": datetime.fromtimestamp(t0_wall + t_start).strftime("%H:%M:%S"), "wall_end": round(t0_wall + t_end, 2),
            "asr_s": round(done - a, 3), "lag_s": round(done - (t0_wall + t_end), 2), "_at": done,
        })
    with writer.lock:
        for m in writer.pending_me:
            m["_at"] = 0
        writer.tick()


# MARK: default input (fallback to the built-in mic and its restore)

def tap_input():
    """Default input as {name, uid, transport}, read by the capture binary (no permission needed)."""
    try:
        r = subprocess.run([str(TAP), "input"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    parts = r.stdout.strip().split("\t")
    return dict(zip(("name", "uid", "transport"), parts)) if r.returncode == 0 and len(parts) == 3 else None


def set_input(*args):
    try:
        return subprocess.run([str(TAP), "set-input", *args], capture_output=True, text=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def fallback_to_builtin(sd, writer):
    cur = tap_input()
    if not cur or cur["transport"] == "builtin":
        log("fallback: the input is already the built-in mic, nothing to switch")
        return {"skipped": True}
    if not set_input("--builtin"):
        log("fallback: could not switch to the built-in mic")
        return {"skipped": True}
    info = {"from": cur, "to": tap_input(), "at": datetime.now().isoformat(timespec="seconds"), "restored": False}
    (sd / "input-fallback.json").write_text(json.dumps(info, ensure_ascii=False, indent=1))
    writer.system(f"The call audio was unreadable: switched the microphone from \"{cur['name']}\" to the Mac's built-in one. It goes back at the end of the call.")
    return info


def restore_input(sd, writer=None):
    """Puts back the input switched by the fallback, unless the user has changed it by hand meanwhile."""
    f = sd / "input-fallback.json"
    if not f.exists():
        return
    info = json.loads(f.read_text())
    if info.get("restored") or info.get("skipped"):
        return
    cur = tap_input()
    if cur and info.get("to") and cur["uid"] == info["to"]["uid"]:
        ok = set_input("--uid", info["from"]["uid"])
        log(f"restore input to {info['from']['name']}: {'ok' if ok else 'FAILED'}")
        if writer and ok:
            writer.system(f"Microphone set back to \"{info['from']['name']}\".")
        info["restored"] = ok
    else:
        log("restore input: the input was changed by hand meanwhile, left as it is")
        info["restored"] = "changed-by-hand"
    info["restored_at"] = datetime.now().isoformat(timespec="seconds")
    f.write_text(json.dumps(info, ensure_ascii=False, indent=1))


class Supervisor:
    """Repairs the live capture: a stream at a wrong rate or with no data restarts the capture (twice in 5 min per stream), then for the call audio falls back to the built-in mic if config allows it."""

    def __init__(self, sd, writer):
        self.sd, self.writer = sd, writer
        self.kills = {"me": [], "them": []}
        self.fallback = None
        self.given_up = set()
        self.started_at = time.time()

    def check(self):
        now = time.time()
        if now - self.started_at < 20:
            return
        for spk, h in list(HEALTH.items()):
            if spk in self.given_up:
                continue
            stalled = now - h["last"] > 20
            if h["bad"] < 2 and not stalled:
                continue
            why = "no data for %ds" % (now - h["last"]) if stalled else "wrong rate"
            h["bad"], h["last"] = 0, now
            self.kills[spk] = [k for k in self.kills[spk] if now - k < 300]
            if len(self.kills[spk]) < 2:
                self.kills[spk].append(now)
                log(f"stream {spk} unhealthy ({why}): restarting the capture")
                stop_tap(self.sd)
            elif spk == "them" and self.fallback is None and CFG.get("fallback_builtin_mic", True):
                log(f"stream them still unhealthy ({why}): falling back to the built-in mic")
                self.fallback = fallback_to_builtin(self.sd, self.writer)
                self.kills["them"] = []
            else:
                self.given_up.add(spk)
                who = "The call audio" if spk == "them" else "Your microphone audio"
                self.writer.system(f"{who} is not arriving properly and could not be repaired: the transcript from here on may be incomplete.")


def main():
    ap = argparse.ArgumentParser(description="Live call transcriber: live = capture app + Parakeet, sim = two WAV files paced in real time, restore = put back a microphone switched by the fallback.")
    ap.add_argument("mode", choices=["live", "sim", "restore"])
    ap.add_argument("--session-dir", required=True)
    ap.add_argument("--me-name", default=CFG.get("me_name", "Me"))
    ap.add_argument("--them-name", default=CFG.get("them_name", "Others"))
    ap.add_argument("--me", help="sim: wav of my side")
    ap.add_argument("--them", help="sim: wav of their side")
    ap.add_argument("--max-minutes", type=float, default=120)
    a = ap.parse_args()

    sd = Path(a.session_dir)
    if a.mode == "restore":
        restore_input(sd)
        return
    sd.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    in_q = queue.Queue()
    writer = Writer(sd, {"me": a.me_name, "them": a.them_name, "system": "System"})
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    worker = threading.Thread(target=asr_worker, args=(in_q, writer, stop), daemon=True)
    worker.start()
    if not ready_flag.wait(timeout=180):
        log("model did not load in 180 s")
        sys.exit(2)
    t0 = CLOCK["t0"] = time.time()
    (sd / "status.json").write_text(json.dumps({"pid": os.getpid(), "t0": t0, "mode": a.mode, "started": datetime.now().isoformat(timespec="seconds")}))
    log(f"ready, session dir {sd}")

    readers = []
    tap_proc = None
    sup = Supervisor(sd, writer)
    if a.mode == "sim":
        for spk, path in (("me", a.me), ("them", a.them)):
            if path:
                seg = Segmenter(spk, in_q, t0)
                readers.append(threading.Thread(target=read_stream, args=(path, seg, stop, t0), daemon=True))
    else:
        fifos = {s: sd / f"{s}.fifo" for s in ("me", "them")}
        for f in fifos.values():
            if not f.exists():
                os.mkfifo(f)
        tap_proc = start_tap(sd, fifos)
        for spk, f in fifos.items():
            seg = Segmenter(spk, in_q, t0)
            readers.append(threading.Thread(target=read_stream, args=(f, seg, stop), daemon=True))
    for r in readers:
        r.start()

    deadline = t0 + a.max_minutes * 60
    quick = 0
    while not stop.is_set() and time.time() < deadline:
        if all(not r.is_alive() for r in readers):
            if a.mode == "sim" or not restartable(tap_proc):
                break
            quick = quick + 1 if time.time() - sup.started_at < 15 else 0
            if quick >= 5:
                writer.system("The audio capture stops as soon as it starts: transcription interrupted, check the Microphone and System Audio Recording permissions.")
                break
            log(f"tap ended, restarting{f' (quick failure {quick}, waiting {2 * quick}s)' if quick else ''}")
            stop.wait(2 * quick)
            if stop.is_set():
                break
            HEALTH.clear()
            tap_proc = start_tap(sd, fifos)
            sup.started_at = time.time()
            readers = [threading.Thread(target=read_stream, args=(f, Segmenter(s, in_q, t0), stop), daemon=True) for s, f in fifos.items()]
            for r in readers:
                r.start()
        elif a.mode == "live":
            sup.check()
        time.sleep(0.5)
    stop.set()
    if tap_proc:
        stop_tap(sd)
    worker.join(timeout=30)
    if a.mode == "live":
        restore_input(sd, writer)
    (sd / "status.json").write_text(json.dumps({"pid": None, "t0": t0, "mode": a.mode, "ended": datetime.now().isoformat(timespec="seconds")}))
    log("stopped")


def start_tap(sd, fifos):
    # The .app gives the capture its own, stable permission identity (mic + System Audio Recording); -g -j keeps it off screen.
    target = APP if APP.exists() else None
    if target:
        subprocess.run(["/usr/bin/open", "-g", "-j", "-n", "-a", str(target), "--stderr", str(sd / "tap.log"), "--args",
                        "run", "--them", str(fifos["them"]), "--me", str(fifos["me"]), "--pidfile", str(sd / "tap.pid")], check=True)
        return "app"
    return subprocess.Popen([str(TAP), "run", "--them", str(fifos["them"]), "--me", str(fifos["me"]), "--pidfile", str(sd / "tap.pid")],
                            stderr=open(sd / "tap.log", "a"))


def restartable(tap_proc):
    return tap_proc is not None


def stop_tap(sd):
    pf = sd / "tap.pid"
    if pf.exists():
        try:
            os.kill(int(pf.read_text().strip()), signal.SIGTERM)
        except (ProcessLookupError, ValueError):
            pass


if __name__ == "__main__":
    main()
