# Install everything — instructions for the AI agent that sets up the live call assistant

Read this whole file first, then `README.md`. You are the coordinator. Three parts get installed at the same time by three helpers, and you wire them together and prove the whole chain works on a real (simulated) call. Each part has its own `INSTALL.md` with goals and checks. They are not scripts: every Mac is different, so inspect, adapt, and prove each goal with its check.

| Part | Folder | Its instructions |
|---|---|---|
| Audio capture app + calendar watcher | `mac-automation/` | `mac-automation/INSTALL.md` |
| Local transcriber (Parakeet) | `parakeet/` | `parakeet/INSTALL.md` |
| Analyst skill for Claude Code | `skill/` | `skill/INSTALL.md` |

## How the parts talk to each other

Get these contracts right and the parts fit. Every one of them has a check in the end-to-end test below.

1. **`config.json`** at the repo root is the one settings file all three read. The watcher and the transcriber load it from the repo root, or from the path in the `LIVE_CALL_CONFIG` environment variable (used for tests).
2. **Watcher → analyst:** about `prep_minutes` before a call (an event with a video link and at least one other person), the watcher writes the session folder `sessions/<date>-<HHMM>-<title>/` with `event.json` and `prompt.md`, then runs `analyst_command`. `prompt.md` holds `/live-call-analyst <session folder>`. `event.json` holds:
   - the event: `id`, `title`, `start`, `end`, `link`, `organizer`, `attendees`, `description`;
   - `me_name`, `them_name`, `python`, `feed`, `facts_sheet`, `transcript`.
3. **Watcher → transcriber:** about `lead_minutes` before the call, the watcher runs `<python> parakeet/transcriber.py live --session-dir <session> --max-minutes N` in the background.
4. **Transcriber → capture app:** the transcriber creates `me.fifo` and `them.fifo` in the session folder, then launches `mac-automation/build/LiveCallCapture.app` with `run --them … --me … --pidfile <session>/tap.pid`. The app writes 16 kHz mono s16le into both FIFOs. For `input` / `set-input`, the transcriber calls the bare binary `mac-automation/build/call-audio-tap`.
5. **Transcriber → analyst:** the transcriber writes `transcript.jsonl`, `transcript.md` and `status.json` (`pid`, `t0`, then `ended`). The analyst runs `<python> parakeet/feed.py <session>` under the Monitor tool. It gets the new lines every ~8 s and, at the end, `=== CALL ENDED: transcriber stopped ===`.
6. **Watcher → transcriber, after the call:** the watcher stops the transcriber with SIGTERM once the call is over. That means after `tail_minutes`, and once the call side has been quiet for `overrun_quiet_minutes`, never later than `overrun_max_minutes`. The transcriber stops the app and writes `ended`. The watcher also stops it if the event is cancelled or declined.

## Step 0 — prerequisites (you, before anything else)

Check, and stop with a clear message if one is missing:
- Apple Silicon Mac (`uname -m` = `arm64`): the transcriber needs the Apple GPU;
- macOS 14.4 or later (`sw_vers`);
- Xcode Command Line Tools (`xcode-select -p`);
- a native arm64 Python ≥ 3.11 available or installable;
- ~3 GB free disk for the model;
- Claude Code installed (`command -v claude`) with a version that has the Monitor tool;
- a calendar the Mac can read from the command line (see `mac-automation/INSTALL.md` B1).

## Step 1 — ask the user once, up front

Ask everything in one message so they can answer once:
1. Their name as it should appear in the transcript (`me_name`), and the label for the other side (default "Others").
2. Which calendar they use (Google, iCloud / Calendar.app, Outlook) and which CLI, if any, they already use for it.
3. Tell them every call is followed (an event with a video link and at least one other person) and that they leave one out by closing its analyst session. Ask only whether some meetings have a link but no visible guests and must be followed anyway: their titles go in `opt_in_titles`.
4. The folder the analyst should open in, the one whose data and tools it may read (`analyst_workdir`), and what data their calls are usually about.
5. A bundle id prefix for the capture app (e.g. `com.theircompany`).
6. OK to download the 2.3 GB speech model now.

Also tell them now that later they will need to click **Allow** on two macOS dialogs, Microphone and System Audio Recording, and that you will ask before installing anything that runs in the background.

Then copy `config.example.json` to `config.json` and fill what you know. The helpers complete the rest.

## Step 2 — install the three parts in parallel

Launch three helpers at the same time, one per part (subagents, if your environment has them; otherwise do the parts one after the other in this order: parakeet, mac-automation, skill). Give each:
- the path of its `INSTALL.md`, the repo path and the user's answers from Step 1;
- the instruction to **not** talk to the user directly. When a step needs the user, the helper stops at that step and returns what it needs. The permission dialogs (`mac-automation` A3) and the LaunchAgent (`mac-automation` B4) are always left to you;
- the instruction to change only files inside the repo and its own install targets (the skills folder, `mac-automation/build/`, `parakeet/.venv`). They may not touch other system settings;
- the instruction to report the results of every check, not just "done".

Notes for the coordinator:
- The parakeet helper's model download is the longest step; the other two do not wait for it.
- The skill helper's dry run needs only a Python 3 for `feed.py` (standard library). Any `python3` works until the venv exists.

## Step 3 — wire them

When the three report back:
- `config.json`:
  - `python` = the venv Python from parakeet;
  - `calendar_command` from mac-automation;
  - `analyst_command` with the absolute path of `claude`;
  - `analyst_workdir`, `opt_in_titles`, `opt_in_domains`, `me_name`, `them_name`;
  - no placeholder left (`/ABSOLUTE/PATH/TO` must not appear).
- The capture app and the bare binary exist in `mac-automation/build/`. If the user chose other paths, set `capture_app` / `capture_bin`.
- The skill's "Data sources" section is filled.
- Run the A3 permission test of `mac-automation/INSTALL.md` with the user now, if the helper left it to you.
- **Check:** `<python> mac-automation/watcher/call_watch.py --dry-run` runs on today's real calendar without errors, and every path it prints exists.

## Step 4 — end-to-end test on a simulated call (with the user at the Mac)

The goal is to see the full chain work once:
**calendar event → watcher → analyst opens and prepares → capture → transcript → analyst suggestions → stop at the end.**

1. Make the test call audio: `<python> parakeet/test/make_test_call.py <scratch>/call`.
2. Make a test config: a copy of `config.json` in the scratch folder with:
   - `sessions_dir` set to `<scratch>/sessions`, so test sessions stay out of the real folder;
   - nothing to opt in: the test event below has a guest, so it is followed;
   - `prep_minutes` 3, `lead_minutes` 2, `tail_minutes` 1, `overrun_quiet_minutes` 1, `overrun_max_minutes` 5.
3. Make an events file with one event in the plain shape: a test title on the user's real topic (e.g. "Weekly marketing sync (test)"), one guest (`guest@example.com`), a fake `https://meet.google.com/aaa-bbbb-ccc` link, starting 3 minutes from now and ending 6 minutes from now.
4. With `LIVE_CALL_CONFIG=<scratch>/config.json`, run the watcher with `--events-file <file>` once every 30 seconds (a small loop in the background), and keep its output.
5. Expected sequence and checks:
   - **PREP:** a Terminal window opens with Claude Code running `/live-call-analyst <session>`. The session starts the facts sheet. `event.json` and `prompt.md` are in the session folder.
   - **LISTEN:** `transcriber.started`, then `status.json` with a pid. `tap.log` shows the capture started.
   - **During the "call":** play `<scratch>/call/them.wav` with `afplay` through the Mac's output, so the process tap hears it as the call side. Ask the user to say one sentence into the microphone. Within ~10 s of each sentence, `transcript.md` shows it on the right side. The analyst session reacts to the new lines. If the test script says a number that contradicts the facts sheet, it should flag it.
   - **STOP:** after the end, plus 1 minute of tail and 1 quiet minute, the watcher prints `STOP`. `status.json` gets `ended`, the app process is gone (`tap.pid` not alive), and the analyst receives `=== CALL ENDED` and writes its recap.
   - No `input-fallback.json` was left un-restored. If the repair ladder switched the mic, it must be switched back.
6. Stop the test loop and delete the scratch folder (it holds only synthetic audio and transcripts).

If a step fails, fix it at its part (its `INSTALL.md` has the checks), then run Step 4 again from the start. Do not call the install done until Step 4 passes end to end.

## Step 5 — switch it on (after the user confirms)

Install the LaunchAgent as in `mac-automation/INSTALL.md` B4, then check the log gets its first line within a minute.

## Step 6 — tell the user

In plain words:
- what is installed and where;
- that every call is followed (video link + at least one other person), that closing the analyst session when it opens leaves that call out, and that `opt_in_titles` / `opt_in_domains` in `config.json` add meetings with no visible guests (effective at the next minute);
- where the sessions live (`sessions/`) and that they can delete them;
- how to switch it off (`launchctl bootout gui/$(id -u)/<label>`) and back on (`launchctl bootstrap …`);
- the privacy points:
  - no audio is written to disk;
  - the transcript stays on the Mac, but its text goes to Claude during the call;
  - they should tell the other participants that the call is transcribed, and follow their company's and their country's consent rules;
- the known limits from `README.md`;
- the result of every check, including what could not be tested.
