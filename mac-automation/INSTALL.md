# Install the Mac automations — instructions for an AI agent

You are installing the macOS side of the live call assistant: the audio capture app and the calendar watcher. Do not run a fixed script: inspect the machine, adapt to what it has, and prove each goal with its check before moving on. Ask the user only when a step really needs them (a permission click, a choice about their calendar). Never change a system setting without telling them first.

## What this part does

- `capture/CallAudioTap.swift`: a small command-line program that captures the call audio as 16 kHz mono s16le into two FIFOs:
  - the call side ("them"): a Core Audio global process tap, which is a copy of what the Mac plays, so the speakers or headphones are never touched;
  - the user's microphone ("me"): `AVAudioEngine`.
  - It follows device, sample-rate and Bluetooth-profile changes by itself.
  - Commands: `list`, `input`, `set-input`, `selftest`, `selftest-rate`, `run`. Run it with no arguments for the help.
- The same binary wrapped in a `.app` bundle (`LiveCallCapture.app`): macOS gives the Microphone and System Audio Recording permissions to an app identity. A bundle signed once keeps them across runs; a bare binary launched from a terminal or from launchd would ask again, or be silently denied.
- `watcher/call_watch.py`: run every minute by a LaunchAgent. It reads the day's calendar and picks every call: an event with a video link and at least one other person (a guest, or an outside organizer). For each one:
  - about 15 minutes before: it opens the analyst (the `live-call-analyst` skill in Claude Code);
  - about 2 minutes before: it starts the transcriber;
  - during the call: it restarts a crashed transcriber;
  - after the scheduled end: it lets an overrunning call finish;
  - it stops when the call ends or is cancelled.
- `watcher/open-analyst.sh`: the default way to open the analyst, an interactive `claude` session in a new Terminal window.
- `watcher/launchagent.plist.template`: the LaunchAgent, with `{{LABEL}}`, `{{PYTHON}}`, `{{REPO}}`, `{{PATH}}` placeholders.

## Part A — the capture app

### A1. Build the binary

- Requirements: Apple Silicon or Intel Mac on **macOS 14.4 or later** (process taps appeared in 14.2, the API used here is stable from 14.4), Xcode Command Line Tools (`xcode-select -p`; if missing, ask the user to run `xcode-select --install`, which opens a system dialog).
- Compile `capture/CallAudioTap.swift` with `swiftc -O` into `mac-automation/build/call-audio-tap` (the `build/` folder is git-ignored). Frameworks: Foundation, CoreAudio, AudioToolbox, AVFoundation (imported by the file; `swiftc` links them).
- **Check:** `mac-automation/build/call-audio-tap selftest-rate` logs `selftest-rate PASS` and exits 0; `call-audio-tap list` prints the current input and output devices. Neither needs a permission.

### A2. Wrap it in an app bundle with a stable identity

- Create `mac-automation/build/LiveCallCapture.app/Contents/MacOS/call-audio-tap` (a copy of the binary) and `Contents/Info.plist` from `capture/Info.plist`.
- Replace the placeholder bundle id `com.example.live-call-capture` with one of the user's own (reverse domain of their company or their name, e.g. `com.acme.live-call-capture`). The bundle id is the permission identity: keep it stable, because changing it later means granting the permissions again.
- Sign the bundle ad hoc: `codesign --force --sign - mac-automation/build/LiveCallCapture.app`. If the user has a Developer ID certificate, it can be used instead. Ad hoc is enough on their own Mac.
- Keep the bare binary in `mac-automation/build/` too: the transcriber uses it for the read-only `input` command and for `set-input` (the fallback to the built-in mic and its restore), which need no permission.
- **Check:** `codesign -dv mac-automation/build/LiveCallCapture.app` shows the user's identifier; `plutil -lint` on the Info.plist passes.
- Rebuilding: a new build of the binary changes the code signature. With an ad hoc signature macOS may ask for the permissions again after a rebuild. Tell the user.

### A3. Grant the two permissions (needs the user)

- Tell the user what is about to happen: two system dialogs, Microphone and System Audio Recording, for "LiveCallCapture"; they click Allow on both.
- Trigger them with a short real capture: create two FIFOs in a scratch folder, start a reader on each (e.g. a background `cat` into a file, or a small Python reader), then launch the app the way the transcriber does:
  `open -g -j -n -a mac-automation/build/LiveCallCapture.app --stderr <scratch>/tap.log --args run --them <scratch>/them.fifo --me <scratch>/me.fifo --pidfile <scratch>/tap.pid`
  While it runs, play some audio (`say "testing the call capture"` or `afplay` on any sound) and let the user say a few words. Stop it after ~10 seconds with `kill -TERM $(cat <scratch>/tap.pid)`.
- If a dialog does not appear or was dismissed, the permissions live in System Settings › Privacy & Security › Microphone and › Screen & System Audio Recording (the section for system audio only, below the screen recording list). Guide the user there; never try to edit the TCC database.
- Exit code 4 or the log line `system tap could not start` = System Audio Recording not granted.
- **Check:** both captured files are non-empty, grow at ~32 KB per second, and are not all zeros (read them as int16 and check the peak is above a few hundred while audio was playing). `tap.log` shows the tap started and no errors.

## Part B — the calendar watcher

### B1. A calendar source that prints the day's events as JSON

The watcher runs `calendar_command` from `config.json`, with `{date}` replaced by today's date (`YYYY-MM-DD`). It expects a JSON list on stdout, in either shape:
- Google Calendar API events (`id`, `summary`, `start.dateTime`, `end.dateTime`, `hangoutLink` or `conferenceData`, `organizer.email`, `attendees[].email/self/responseStatus`, `location`, `description`). This is what the Google API returns and what most Google CLIs print with a JSON flag;
- or the plain shape: `{id, title, start, end, link, organizer, attendees, description, declined}`, with ISO 8601 times including the UTC offset.

Find out what the user has. Use a CLI they already have authorised if possible; never ask for their password:
- **Google Calendar:**
  - a CLI already authorised (e.g. `gcalcli`) with JSON output;
  - otherwise a 30-line Python adapter on the Google Calendar API with an OAuth token the user creates.
- **Calendar.app / iCloud / Exchange synced into macOS:**
  - `icalBuddy` (Homebrew) plus a small adapter to JSON;
  - or an EventKit script. EventKit asks for the Calendar permission once.
- **Outlook / Microsoft 365:** the Microsoft Graph `calendarView` endpoint through a small adapter.

If you write an adapter, put it in `mac-automation/watcher/` and keep it read-only. Only events with a start, an end and a video link (Meet, Zoom, Teams, Webex) are considered; all-day events and declined ones are skipped.

- **Check:** running the command for today prints valid JSON that `call_watch.py --dry-run` reads (B3).

### B2. Fill `config.json`

Copy `config.example.json` (repo root) to `config.json` if `INSTALL-ALL.md` has not done it already. Then fill:
- `calendar_command`: from B1;
- `opt_in_titles` / `opt_in_domains`: optional, usually empty. Every call with another person is already followed; these add meetings that have a video link but no visible guests;
- `analyst_command`: the default opens `open-analyst.sh` with the absolute path of the user's `claude` binary (`command -v claude`; inside launchd the PATH is minimal, so the absolute path matters);
- `analyst_workdir` (and optionally `workdir_by_domain`): the folder the analyst session opens in. It decides which data and tools the analyst can read;
- the timing keys can stay at their defaults.
Make `watcher/open-analyst.sh` executable.

### B3. Dry runs

- Write a test events file in the plain shape, both with a fake Meet link: one call with a guest starting in 10 minutes, and one event at another hour with no guest (a focus block with a link).
- Run `<python> mac-automation/watcher/call_watch.py --dry-run --events-file <file>` and with `--now` set to a few moments:
  - 20 minutes before: `wait`;
  - 10 minutes before: `PREP` and the analyst command;
  - 1 minute before: `LISTEN` and the transcriber command;
  - after the end plus the tail: nothing to stop, since nothing runs in a dry run.
- Then run it once without `--events-file` to test the real calendar for today.
- **Check:** the call with a guest is followed, the other is `skip (no other participant)`, and the printed commands have absolute paths that exist. `--dry-run` starts nothing and writes nothing.

### B4. The LaunchAgent (after the user confirms)

- Fill the template:
  - `{{LABEL}}`: e.g. `com.<user>.live-call-watcher`;
  - `{{PYTHON}}`: the `python` from `config.json`;
  - `{{REPO}}`: the absolute repo path;
  - `{{PATH}}`: a PATH that reaches the calendar CLI and `claude`, e.g. `/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin` plus the folder of `claude`.
- Create the `sessions/` folder first: the log goes there.
- Install the plist in `~/Library/LaunchAgents/<label>.plist` and load it with `launchctl bootstrap gui/$(id -u) <plist>`. Tell the user before loading it: from then on it runs every minute.
- **Check:** `launchctl print gui/$(id -u)/<label>` shows it loaded with no error exit; `sessions/call_watch.log` gets a line every minute (`wait`, `skip …`, or nothing when there are no calls today). No Python traceback in the log.
- To switch it off: `launchctl bootout gui/$(id -u)/<label>`.

## Report back

The macOS version, the bundle id, the signature, the result of A1–A3 (bytes and peak per side), which calendar source was chosen and why, the `config.json` values (without secrets), the dry-run output, and the LaunchAgent label and status.
