# Live Call Assistant

![Live Call Assistant: on the left the live transcript of a call, on the right Claude Code correcting "$18 per order" to $32.19 from the user's own data](docs/live-call-assistant-demo.gif)

*A synthetic call with an invented company and numbers. The transcript and the suggestions are the tool's real output, played at 2× speed; the two-panel layout is made for this demo. In real use the suggestions appear in the Claude Code session you keep open next to the call.*

A live analyst for your video calls, running on your Mac. It listens to the call locally, transcribes it with Parakeet on the Mac GPU, and a Claude Code session follows the transcript and suggests, while you are still talking:

- **🔢 Correction**: a number said in the call that does not match the data ("Sam says $50 per qualified lead → the data says $80").
- **💬 To say**: a sentence or a move useful right now, with the ready-made line.
- **❓ To ask**: the right question to ask.
- **📎 To know**: context you do not have in your head.

Each suggestion carries a 1–10 importance score, and only what is worth 5/10 or more reaches you. Measured on a real setup: a sentence lands in the transcript about 0.1–0.4 s after it is spoken, and the analyst answers about 15–20 s after the line it reacts to.

## The three parts

| Folder | What it is | What it produces |
|---|---|---|
| [`mac-automation/`](mac-automation/) | A tiny Mac app that captures the call audio (your mic + a **copy** of the system audio through a Core Audio process tap: nothing is rerouted, the call keeps playing normally), and a calendar watcher run by launchd every minute that starts and stops everything around your meetings. | Two live audio streams per call; the start/stop of the other two parts. |
| [`parakeet/`](parakeet/) | The local transcriber: voice detection, Parakeet (`parakeet-tdt-0.6b-v3` via MLX) only when someone speaks, a filter that drops your mic picking up the speakers, and a repair ladder when an audio stream breaks (Bluetooth headsets switching profile, devices changing). | `sessions/<date-time-title>/transcript.jsonl` + `transcript.md`, written live. |
| [`skill/`](skill/) | The Claude Code skill `live-call-analyst`: before the call it prepares a facts sheet from your data, during the call it follows the transcript and writes the suggestions. | The suggestions, in the Claude Code session you keep open next to the call. |

How they talk to each other:

```
calendar ──► call_watch.py (launchd, every minute)
                │ 15 min before: writes sessions/<call>/event.json, opens the analyst  ──►  Claude Code: /live-call-analyst <session>
                │  2 min before: starts transcriber.py live                                      ▲
                ▼                                                                                │ feed.py (new lines every 8 s, via Monitor)
        transcriber.py ──starts──► LiveCallCapture.app ──me.fifo / them.fifo──► transcriber.py ──► transcript.jsonl
                │ after the end, once the call has gone quiet (a 10-minute margin, 60 at most): stop, "=== CALL ENDED: transcriber stopped ==="
```

## Install

This repo is meant to be installed **by an AI agent**, not by a script: every Mac is different (calendar, Python, headset, which data the analyst may read), so each folder has an `INSTALL.md` written for the agent, with goals and checks rather than fixed commands.

Open Claude Code and say:

> Clone https://github.com/stefanopochet/live-call-assistant into a folder where it can stay (the background service runs from there), then read its `INSTALL-ALL.md` and install the Live Call Assistant on this Mac.

It installs the three parts in parallel, connects them, and tests the whole chain on a synthetic call before the first real one. You will be asked a few things only you can answer (your name in the transcript, your calendar, which calls to follow, which data the analyst may read) and to click **Allow** on two macOS permission prompts (Microphone, System Audio Recording).

## Requirements

- A Mac with Apple Silicon and macOS 14.4 or later.
- Xcode Command Line Tools (for `swiftc`).
- Python 3.11 or later (the tested setup: Python 3.11, `parakeet-mlx` 0.5.2, `mlx` 0.32.2).
- About 2.3 GB of disk for the Parakeet model (downloaded once).
- Claude Code, with read access to the data you want the analyst to check (a warehouse, an analytics repo, ads accounts…).
- A way to read your calendar from the command line (the installer finds one).

## Privacy and consent

- **No audio is ever written to disk**: the two streams go through named pipes straight into the transcriber.
- The transcript stays on your Mac, in `sessions/`. Its text is read by the Claude Code analyst session, so it goes to Claude like any other Claude Code conversation: follow your organisation's policy, if any, on what may go there.
- **Tell the other participants that the call is being transcribed.** Many jurisdictions, including several US states, require the consent of every party.
- Every call on your calendar is followed: an event with a video link (Meet, Zoom, Teams, Webex) and at least one other person. Events without a video link are treated as in-person meetings and skipped. To leave out one call, close the analyst session when it opens.

## Day to day

- **Follow a meeting whose guests you cannot see** (e.g. a link with no invitees): add its title to `opt_in_titles` (or a domain to `opt_in_domains`) in `config.json`.
- **Stop everything**: `launchctl bootout gui/$(id -u)/<your LaunchAgent label>`; start again with `launchctl bootstrap`.
- **Where things are**: `sessions/<call>/` holds the event, the transcript, the logs and the facts sheet of each call.
- **Known limits**: speech recognition makes mistakes on names and jargon ("Meta" heard as "meter"); after you switch to a Bluetooth headset mid-call your own side can take ~20 s to settle; with two calls at the same time only one is followed (the Mac has a single audio capture).
