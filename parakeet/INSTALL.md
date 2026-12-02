# Install the transcriber (Parakeet) — instructions for an AI agent

You are installing the local speech-to-text part of the live call assistant on the user's Mac. Do not run a fixed script: inspect the machine, adapt, and prove each goal with its check before moving on. Ask the user only when a step really needs them.

## What this part does

`transcriber.py` turns two audio streams (the user's microphone = "me", the call = "them") into a live transcript, fully on the Mac, with NVIDIA's Parakeet model running on the Apple GPU through `parakeet-mlx`. No audio is written to disk and nothing leaves the machine.

- `live` mode: launches the capture app built in `mac-automation/` and reads its two FIFOs (16 kHz mono s16le).
- `sim` mode: reads two WAV files paced in real time (used for tests).
- `restore` mode: puts back a microphone that the repair ladder had switched to the built-in one.

Output, in the session folder given with `--session-dir`:
- `transcript.jsonl`: one JSON line per utterance with `clock`, `who`, `text`, `speaker` (`me`/`them`/`system`), `t_end` (seconds since start), `wall_end` (epoch);
- `transcript.md`: the same, human readable;
- `status.json`: `{pid, t0, mode, started}` while running, `{pid: null, ..., ended}` when stopped.

`feed.py <session>` prints the new transcript lines every few seconds for the analyst and ends with `=== CALL ENDED: transcriber stopped ===`.

## Goals and checks

### 1. A Python 3.11+ environment with parakeet-mlx

- Requirement: Apple Silicon (`uname -m` = `arm64`). On an Intel Mac stop and tell the user: MLX does not run there.
- Find a native arm64 Python ≥ 3.11 (Homebrew `python@3.11`/`3.12`/`3.13`, `uv`, pyenv… whatever the user already has; check `python3 -c "import platform; print(platform.machine())"` says `arm64`, never `x86_64` under Rosetta).
- Create a virtual environment at `parakeet/.venv` (git-ignored) and install `parakeet-mlx` and `numpy`. Tested with parakeet-mlx 0.5.2 and mlx 0.32.2; newer versions should work, pin those if they don't.
- **Check:** `parakeet/.venv/bin/python -c "import parakeet_mlx, numpy, mlx.core as mx; print(mx.default_device())"` prints a GPU device.

### 2. The model is downloaded once

- The model is `mlx-community/parakeet-tdt-0.6b-v3` (~2.3 GB, Hugging Face cache). Override with `parakeet_model` in `config.json` if needed.
- Download it once with network on, e.g. `parakeet/.venv/bin/python -c "from parakeet_mlx import from_pretrained; from_pretrained('mlx-community/parakeet-tdt-0.6b-v3')"`. Tell the user it is a 2.3 GB download before starting it.
- Afterwards the watcher runs with `HF_HUB_OFFLINE=1`, so the model must be in the cache.
- **Check:** the same command with `HF_HUB_OFFLINE=1` set loads the model with no network access.

### 3. The supervisor logic passes its unit test

- `parakeet/test/test_supervisor.py` exercises the repair ladder (restart the capture, fall back to the built-in mic, give up with a System notice) without any audio.
- **Check:** `parakeet/.venv/bin/python parakeet/test/test_supervisor.py` prints `PASS` on its last line.

### 4. A simulated call is transcribed correctly

- `parakeet/test/make_test_call.py <dir>` builds a short two-sided call with macOS `say` and `afconvert`: `me.wav`, `them.wav` and `script.txt` (what was said).
- Run `parakeet/.venv/bin/python parakeet/transcriber.py sim --session-dir <dir>/session --me <dir>/me.wav --them <dir>/them.wav --max-minutes 3`. It plays both files in real time, so it takes as long as the call (~1–2 minutes) plus the model load.
- **Check:** `<dir>/session/transcript.md` contains the sentences of `script.txt`, each attributed to the right side, in the right order, with small recognition errors at most; `status.json` has `ended`. Also run `parakeet/.venv/bin/python parakeet/feed.py <dir>/session` and check it prints the lines and the `=== CALL ENDED` marker.

## Wiring with the other parts

- Set `"python"` in the root `config.json` to the absolute path of `parakeet/.venv/bin/python`: the watcher launches the transcriber and the analyst runs `feed.py` with it.
- The capture app path defaults to `mac-automation/build/LiveCallCapture.app` (`capture_app` / `capture_bin` in `config.json` override it). `live` mode cannot be tested before that app is built and allowed; the end-to-end test in `INSTALL-ALL.md` covers it.
- `me_name` / `them_name` in `config.json` are the labels in the transcript.

## Report back

The Python path, the package versions, the model cache location, and the result of checks 1–4 (quote the first lines of the simulated transcript).
