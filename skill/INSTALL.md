# Install the analyst skill — instructions for an AI agent

You are installing `live-call-analyst`, the Claude Code skill that follows a call live and suggests corrections, things to say, questions and context to the user. Do not copy it blindly: the skill is only as good as the data it can read. Most of this install is working out which of the user's data sources it may read, read-only, and writing them into the skill.

## What this part does

Claude Code runs the skill as `/live-call-analyst <session folder>` in a visible session, opened by the watcher about 15 minutes before each call.
1. It reads `<session>/event.json`: the event, the transcript labels, the paths, the command that streams the transcript.
2. Before the call, it prepares a facts sheet: the 10–15 numbers and facts most likely to come up, each with its value, period and source.
3. During the call, it arms the Monitor tool on `feed.py`. At each batch of new lines, it writes only the suggestions worth ≥ 5/10, in four kinds: 🔢 Correction, 💬 To say, ❓ To ask, 📎 To know.
4. At the `=== CALL ENDED` marker it writes a 5-line recap and stops.

## Goals and checks

### 1. The skill is where Claude Code finds it

- Copy `skill/live-call-analyst/` to the user's skills folder: `~/.claude/skills/live-call-analyst/` for all their projects, or `<analyst_workdir>/.claude/skills/` for that project only. Ask if unsure; the user-level folder is the usual choice.
- **Check:** in a new Claude Code session in the `analyst_workdir`, the skill appears in the available skills (`/live-call-analyst` autocompletes, or the session lists it when asked).

### 2. The "Data sources" section says what THIS user can read

- Find out, with the user, which data the calls they will follow are about (marketing, sales, finance, product…) and what they can already read from the `analyst_workdir`:
  - a warehouse CLI;
  - MCP servers configured in Claude Code (`claude mcp list`);
  - read-only API tools;
  - exported reports;
  - a notes folder.
- Replace the HTML comment in the "Data sources" section of the installed `SKILL.md` with one line per source: what it holds and the exact command or tool to read it. Keep the sentence that forbids writing to any external system and messaging anyone.
- Read-only means read-only:
  - do not list a tool that can write unless it has a read-only mode, and then name that mode;
  - never put a credential in the file: point to the tool that already holds it.
- **Check:** for each listed source, run one tiny read with the exact command written in the file and confirm it answers within a few seconds (the skill has ~10 minutes before the call and seconds during it).

### 3. The Monitor tool is available

- The skill arms Claude Code's **Monitor** tool on `<python> <feed> <session>`. Check that the user's Claude Code version offers it (`claude --version`; ask the session to list its tools).
- If it is missing, the skill falls back to a background task whose output it reads every few seconds. It works, but it reacts more slowly. Tell the user.
- **Check:** in the test below, the session reacts to new transcript lines without being prompted.

### 4. A dry run on a fake session folder

- Build a session folder by hand:
  - `event.json`: a plausible meeting on the user's real topic, e.g. "Weekly marketing sync" with two invented attendees. Fill `me_name`, `them_name`, `python` (the Parakeet venv Python), `feed` (absolute path of `parakeet/feed.py`), `facts_sheet` and `transcript` (inside the folder). Use the shape that `mac-automation/watcher/call_watch.py` writes in `start()`.
  - `transcript.jsonl` and `transcript.md`: 6–10 utterances in the transcriber's format (`clock`, `who`, `text`, `speaker`, `t_end`, `wall_end`). Include one number that is wrong against the user's real data, and one question addressed to the user.
  - `status.json`: `{"pid": null, "t0": <epoch>, "mode": "sim", "ended": "<iso time>"}`, so `feed.py` prints everything and then the end marker.
  - Alternatively, run the transcriber's `sim` mode on the synthetic call from `parakeet/test/make_test_call.py`.
- Start `claude` in the `analyst_workdir` with `/live-call-analyst <folder>`.
- **Check:**
  - it writes `facts-sheet.md` with sourced numbers from the real data;
  - it flags the wrong number as a 🔢 Correction with the true value and its source;
  - it proposes an answer to the question;
  - it ends with the 5-line recap;
  - it does not write anywhere outside the session folder.

## Wiring with the other parts

- The watcher writes `event.json` and `prompt.md` (`/live-call-analyst <session>`) and runs `analyst_command` from `config.json`. The default opens `mac-automation/watcher/open-analyst.sh`: a new Terminal window with an interactive `claude` session in the right folder. The user watches it on a second screen or beside the call.
- If the user prefers another way to open the session (a desktop app deep link, a terminal multiplexer pane, another terminal app), change `analyst_command` in `config.json`. The placeholders available are `{repo}`, `{session_dir}`, `{prompt_file}`, `{workdir}`, `{name}`.

## Report back

Where the skill was installed, the data sources written into it with the result of their test reads, whether Monitor is available, and the outcome of the dry run (quote the correction it found).
