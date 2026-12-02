# Calendar watcher, run every minute by launchd: before any video call with at least one other person opens the analyst and starts the local transcriber; restarts a crashed transcriber, lets an overrunning call finish, stops when the call ends or is cancelled.
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
CFG = json.loads(Path(os.environ.get("LIVE_CALL_CONFIG") or ROOT / "config.json").read_text())
PY = CFG.get("python") or sys.executable
TRANSCRIBER = ROOT / "parakeet" / "transcriber.py"
SESSIONS = Path(CFG.get("sessions_dir") or ROOT / "sessions")
QUIET = timedelta(minutes=CFG.get("overrun_quiet_minutes", 3))  # after the scheduled end, stop once the call has been silent this long
OVERRUN = timedelta(minutes=CFG.get("overrun_max_minutes", 60))  # and never later than this after the scheduled end
MAX_RESTARTS = CFG.get("max_transcriber_restarts", 5)
CALL_LINK = re.compile(r"https://[^\s\"'<>]*(meet\.google\.com|zoom\.us|teams\.microsoft\.com|teams\.live\.com|webex\.com)[^\s\"'<>]*")


def raw_events(now, events_file):
    """The day's events as a JSON list: from a file (tests) or from the user's `calendar_command` ({date} = today, YYYY-MM-DD)."""
    if events_file:
        return json.loads(Path(events_file).read_text())
    day = now.astimezone().date().isoformat()
    cmd = [part.replace("{date}", day) for part in CFG["calendar_command"]]
    return json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)


def normalize(e):
    """Accepts a Google Calendar API event or the plain shape {id, title, start, end, link, organizer, attendees, description, declined}."""
    if "summary" not in e:
        return {"id": str(e["id"]), "title": e.get("title", ""), "start": e.get("start"), "end": e.get("end"), "link": e.get("link"),
                "organizer": e.get("organizer") or "", "attendees": e.get("attendees") or [], "description": (e.get("description") or "")[:1500],
                "declined": bool(e.get("declined"))}
    me = next((a for a in e.get("attendees", []) if a.get("self")), {})
    link = e.get("hangoutLink") or next((p.get("uri") for p in e.get("conferenceData", {}).get("entryPoints", []) if p.get("entryPointType") == "video"), None)
    if not link:
        m = CALL_LINK.search(f"{e.get('location') or ''} {e.get('description') or ''}")
        link = m.group(0) if m else None
    org = e.get("organizer", {})
    guests = [a.get("email") for a in e.get("attendees", []) if not a.get("self") and not a.get("resource") and a.get("email")]
    if not org.get("self") and "@" in org.get("email", "") and not org["email"].endswith("calendar.google.com") and org["email"] not in guests:
        guests.append(org["email"])  # an outside organizer who hid the guest list is still the other side of the call
    return {"id": e["id"], "title": e.get("summary", ""), "start": e.get("start", {}).get("dateTime"), "end": e.get("end", {}).get("dateTime"),
            "link": link, "organizer": org.get("email", ""), "description": (e.get("description") or "")[:1500],
            "attendees": guests, "declined": me.get("responseStatus") == "declined"}


def events(now, events_file=None):
    evs = []
    for e in map(normalize, raw_events(now, events_file)):
        if not (e["start"] and e["end"] and e["link"]) or e["declined"]:  # all-day events and events without a video link are not calls
            continue
        e["start"], e["end"] = datetime.fromisoformat(e["start"]), datetime.fromisoformat(e["end"])
        evs.append(e)
    seen, uniq = set(), []
    for ev in sorted(evs, key=lambda x: x["start"]):
        key = (ev["title"], ev["start"])
        if key not in seen:  # the same meeting can sit in two calendars
            seen.add(key)
            uniq.append(ev)
    return uniq


def domain(email):
    return (email or "").lower().rsplit("@", 1)[-1]


def title_in(ev):
    return any(t.lower() == ev["title"].lower() for t in CFG.get("opt_in_titles", []))


def opted_in(ev):
    """Every video call with at least one other person; a title in `opt_in_titles` or a participant on `opt_in_domains` is followed even when no other person is visible."""
    doms = {d.lower() for d in CFG.get("opt_in_domains", [])}
    return bool(ev["attendees"]) or title_in(ev) or any(p and domain(p) in doms for p in [ev["organizer"], *ev["attendees"]])


def pick(evs):
    """The calls to follow, one per group of overlapping calls: the Mac has a single audio capture, so two calls at the same time get one listener and one analyst."""
    def rank(ev):  # the one already launched wins, then a listed title, then the bigger meeting
        return ((session_dir(ev) / "analyst.launched").exists(), title_in(ev), len(ev["attendees"]))
    chosen = []
    for ev in (e for e in evs if opted_in(e)):
        clash = next((c for c in chosen if ev["start"] < c["end"] and c["start"] < ev["end"]), None)
        if clash is None:
            chosen.append(ev)
        elif rank(ev) > rank(clash):
            chosen[chosen.index(clash)] = ev
    return chosen


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40]


def session_dir(ev):
    return SESSIONS / f"{ev['start'].astimezone():%Y-%m-%d-%H%M}-{slug(ev['title'])}"


def read_json(p):
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def alive(sd):
    """Pid of the session's transcriber if it is running (status.json once the model is loaded, transcriber.pid before)."""
    for pid in (read_json(sd / "status.json").get("pid"), read_json(sd / "transcriber.pid").get("pid")):
        if pid:
            try:
                os.kill(pid, 0)
                return pid
            except OSError:
                pass
    return None


def crashed(sd, now):
    """Started, not running, and it never wrote 'ended': it died during the call."""
    started = sd / "transcriber.started"
    if not started.exists() or "ended" in read_json(sd / "status.json"):
        return False
    if not (sd / "status.json").exists() and now.timestamp() - started.stat().st_mtime < 240:
        return False  # still loading the model
    return True


def last_call_audio(sd):
    """Wall time of the last thing heard from the call (their side), else when the transcriber started."""
    t0 = read_json(sd / "status.json").get("t0") or 0
    last = None
    try:
        for line in (sd / "transcript.jsonl").read_text().splitlines():
            u = json.loads(line)
            if u.get("speaker") == "them":
                last = u.get("wall_end") or t0 + u["t_end"]
    except Exception:
        pass
    if last is None and (sd / "transcriber.started").exists():
        last = (sd / "transcriber.started").stat().st_mtime
    return last


def workdir(ev):
    """The folder the analyst session opens in: the first `workdir_by_domain` match among the participants, else `analyst_workdir`."""
    by_domain = {d.lower(): w for d, w in CFG.get("workdir_by_domain", {}).items()}
    for p in [ev["organizer"], *ev["attendees"]]:
        if p and domain(p) in by_domain:
            return by_domain[domain(p)]
    return CFG.get("analyst_workdir") or str(Path.home())


def start(ev, dry):
    """Writes event.json and prompt.md in the session folder, then runs `analyst_command` to open the visible analyst session."""
    sd = session_dir(ev)
    loc = ev["start"].astimezone()
    name = f"call-live-{slug(ev['title'])}-{loc:%m%d}"
    prompt = sd / "prompt.md"
    fill = {"{repo}": str(ROOT), "{session_dir}": str(sd), "{prompt_file}": str(prompt), "{workdir}": workdir(ev), "{name}": name}
    cmd = []
    for part in CFG["analyst_command"]:
        for k, v in fill.items():
            part = part.replace(k, v)
        cmd.append(part)
    plan = [f"session dir {sd}", "analyst: " + " ".join(cmd)]
    if dry:
        return plan
    sd.mkdir(parents=True, exist_ok=True)
    event = {**ev, "start": ev["start"].isoformat(), "end": ev["end"].isoformat(), "me_name": CFG.get("me_name", "Me"),
             "them_name": CFG.get("them_name", "Others"), "python": PY, "feed": str(ROOT / "parakeet" / "feed.py"),
             "facts_sheet": str(sd / "facts-sheet.md"), "transcript": str(sd / "transcript.md")}
    (sd / "event.json").write_text(json.dumps(event, ensure_ascii=False, indent=1))
    prompt.write_text(f"/live-call-analyst {sd}\n")
    r = subprocess.run(cmd, capture_output=True, text=True)
    (sd / "analyst.launched").write_text(f"exit {r.returncode}\n{r.stdout}{r.stderr}")
    return plan


def start_transcriber(sd, ev, now, dry):
    minutes = max(30, int((ev["end"] + OVERRUN - now).total_seconds() / 60) + 5)
    cmd = [PY, str(TRANSCRIBER), "live", "--session-dir", str(sd), "--max-minutes", str(minutes)]
    if not dry:
        sd.mkdir(parents=True, exist_ok=True)
        p = subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=open(sd / "transcriber.log", "a"))
        (sd / "transcriber.pid").write_text(json.dumps({"pid": p.pid}))
        (sd / "transcriber.started").write_text(datetime.now().isoformat(timespec="seconds"))
    return ["transcriber: " + " ".join(cmd)]


def stop(sd, pid, dry):
    if not dry:
        os.kill(pid, 15)


def restore_inputs(dry):
    """Safety net: a fallback to the built-in mic left behind by a transcriber that died is undone here."""
    for f in SESSIONS.glob("*/input-fallback.json"):
        info = read_json(f)
        if info.get("restored") or info.get("skipped") or alive(f.parent):
            continue
        print(f"RESTORE input of {f.parent.name}{' [dry-run]' if dry else ''}")
        if not dry:
            subprocess.run([PY, str(TRANSCRIBER), "restore", "--session-dir", str(f.parent)], capture_output=True, text=True)


def main():
    ap = argparse.ArgumentParser(description="Calendar watcher of the live call assistant (launchd runs it every minute).")
    ap.add_argument("--dry-run", action="store_true", help="print what would happen, start nothing")
    ap.add_argument("--now", help="ISO time to simulate (dry-run tests)")
    ap.add_argument("--events-file", help="read the events from this JSON file instead of calendar_command (tests)")
    a = ap.parse_args()
    now = datetime.fromisoformat(a.now) if a.now else datetime.now(timezone.utc).astimezone()
    prep, lead, tail = (timedelta(minutes=CFG.get(k, d)) for k, d in (("prep_minutes", 15), ("lead_minutes", 2), ("tail_minutes", 10)))
    dry = " [dry-run]" if a.dry_run else ""
    evs = events(now, a.events_file)
    current = {ev["id"] for ev in pick(evs)}
    for ev in evs:
        sd = session_dir(ev)
        tag = f"{ev['start'].astimezone():%H:%M} {ev['title']}"
        if ev["id"] not in current:
            print(f"skip ({'overlaps a followed call' if opted_in(ev) else 'no other participant'}): {tag}")
            continue
        pid = alive(sd)
        acted = False
        if ev["start"] - prep <= now < ev["end"] and not (sd / "analyst.launched").exists():
            print(f"PREP {tag}: the analyst session prepares the facts sheet{dry}")
            for line in start(ev, a.dry_run):
                print("   ", line)
            acted = True
        if ev["start"] - lead <= now < ev["end"] + OVERRUN and not pid:
            restarts = len((sd / "transcriber.restarts").read_text().split()) if (sd / "transcriber.restarts").exists() else 0
            if not (sd / "transcriber.started").exists() and now < ev["end"]:
                print(f"LISTEN {tag}{dry}")
            elif crashed(sd, now) and restarts < MAX_RESTARTS:
                print(f"RESTART {tag}: the transcriber died during the call (restart {restarts + 1}/{MAX_RESTARTS}){dry}")
                if not a.dry_run:
                    with open(sd / "transcriber.restarts", "a") as f:
                        f.write(datetime.now().isoformat(timespec="seconds") + "\n")
            else:
                restarts = None
            if restarts is not None:
                for line in start_transcriber(sd, ev, now, a.dry_run):
                    print("   ", line)
                acted = True
        if acted:
            continue
        if pid and now >= ev["end"] + tail:
            last = last_call_audio(sd)
            quiet = last is None or now.timestamp() - last >= QUIET.total_seconds()
            if quiet or now >= ev["end"] + OVERRUN:
                print(f"STOP {tag} (pid {pid}){' after the overrun limit' if not quiet else ''}{dry}")
                stop(sd, pid, a.dry_run)
            else:
                print(f"OVERRUN {tag}: the call is still active (last speech {int(now.timestamp() - last)}s ago), keeping it on")
        else:
            print(f"wait: {tag} ({'running' if pid else 'idle'})")
    # a session whose event disappeared from the calendar or was declined: the call is cancelled, stop listening
    for sd in sorted(SESSIONS.glob(f"{now.astimezone():%Y-%m-%d}-*")):
        ev_id = read_json(sd / "event.json").get("id")
        pid = alive(sd)
        if ev_id and pid and ev_id not in current:
            print(f"STOP {sd.name} (pid {pid}): the event was cancelled or declined{dry}")
            stop(sd, pid, a.dry_run)
    restore_inputs(a.dry_run)


if __name__ == "__main__":
    main()
