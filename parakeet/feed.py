# Tails a session's transcript.jsonl for the live analyst's Monitor: batches new lines every few seconds, resumes where it stopped, exits when the call ends.
import json
import sys
import time
from pathlib import Path

sd = Path(sys.argv[1])
every = float(sys.argv[2]) if len(sys.argv) > 2 else 8.0  # seconds between batches: fewer turns, never a flood of events
tj, st, posf = sd / "transcript.jsonl", sd / "status.json", sd / "feed.pos"
while not tj.exists():
    time.sleep(0.5)
pos = int(posf.read_text()) if posf.exists() else 0  # a re-armed Monitor does not replay what it already sent
pending, last_flush, ended_at = [], time.time(), None
while True:
    with open(tj, "rb") as f:
        f.seek(pos)
        raw = f.read()
    raw = raw[: raw.rfind(b"\n") + 1]  # a half-written line waits for the next round
    pos += len(raw)
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            u = json.loads(line)
        except json.JSONDecodeError:
            continue
        pending.append(f"[{u['clock']}] {u['who']}: {u['text']}")
    try:
        ended = json.loads(st.read_text()).get("ended")
    except Exception:
        ended = None
    if pending and (time.time() - last_flush >= every or ended):
        print("\n".join(pending), flush=True)
        posf.write_text(str(pos))
        pending, last_flush = [], time.time()
    if ended:
        ended_at = ended_at or time.time()
        if time.time() - ended_at > 3 and not pending:
            print("=== CALL ENDED: transcriber stopped ===", flush=True)
            break
    time.sleep(0.5)
