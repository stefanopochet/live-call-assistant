# Builds a fake two-sided call (them.wav = call side, me.wav = mic side, 16 kHz mono) with macOS `say`; all content is invented test data.
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

SR = 16000
ME_VOICE = "Eddy (English (US))"  # any installed voice works: `say -v '?'` lists them
LINES = [
    ("them", "Daniel", "Okay everyone, let's start with last week's numbers. Our cost per lead was about fifty dollars, so we are well below target."),
    ("me", ME_VOICE, "Good. And what was the conversion rate from lead to customer?"),
    ("them", "Samantha", "I think it was around twenty percent. Alex, do you know why the October campaign stopped delivering on Friday?"),
    ("me", ME_VOICE, "Let me check. I think it hit a budget limit."),
    ("them", "Daniel", "Also, the new website went live on Thursday, and sign-ups went up by fifteen percent."),
    ("them", "Samantha", "So the next step is to decide if we double the weekly budget."),
    ("me", ME_VOICE, "Before scaling, I would like to look at the repeat purchase rate."),
    ("them", "Daniel", "Sure. Let's take that offline. Anything else?"),
]
GAP = 1.2


def tts(voice, text, tmp):
    aiff, wav = tmp / "x.aiff", tmp / "x.wav"
    subprocess.run(["/usr/bin/say", "-v", voice, "-o", str(aiff), text], check=True)
    subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(wav)], check=True)
    with wave.open(str(wav)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")


def main(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tracks = {"me": [], "them": []}
    t = 1.0
    script = []
    with tempfile.TemporaryDirectory() as d:
        for side, voice, text in LINES:
            a = tts(voice, text, Path(d))
            tracks[side].append((int(t * SR), a))
            script.append(f"{t:6.1f}s {side:4} {text}")
            t += len(a) / SR + GAP
    total = int((t + 1) * SR)
    rng = np.random.default_rng(0)
    for side, parts in tracks.items():
        x = (rng.normal(0, 30, total)).astype(np.int32)  # faint room noise, like a real line
        for start, a in parts:
            x[start : start + len(a)] += a
        with wave.open(str(out / f"{side}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(np.clip(x, -32768, 32767).astype("<i2").tobytes())
    (out / "script.txt").write_text("\n".join(script) + "\n")
    print(f"wrote {out}/me.wav, them.wav ({total / SR:.1f}s), script.txt")


if __name__ == "__main__":
    main(sys.argv[1])
