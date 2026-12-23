"""Turns speech into text. A process of its own, because it takes a lot of memory
that should be free again afterwards, and a processor that is too old for it ends it at once.

Each request is a line of JSON with the size of the sound, and then the sound. Each answer is a line
of JSON. The first one says that the model is loaded.
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
from typing import Any

RATE = 16_000  # what the models are made for
SILENCE = 0.004  # from here on it could be a voice. In silence, the models make up words.


def decode(data: bytes) -> Any:
    """WAV, Ogg, FLAC or MP3 as one channel with the rate of the models."""
    import numpy as np
    import soundfile

    sound, rate = soundfile.read(io.BytesIO(data), dtype="float32", always_2d=True)
    voice = sound.mean(axis=1)
    if rate == RATE:
        return voice
    if rate > RATE:  # take out what is too high for the lower rate, or it comes back as noise
        at = np.arange(-32, 33)
        taps = np.sinc(at * RATE / rate) * np.hamming(65)
        voice = np.convolve(voice, taps / taps.sum(), mode="same")
    times = np.arange(int(len(voice) * RATE / rate)) * rate / RATE
    return np.interp(times, np.arange(len(voice)), voice).astype("float32")


def is_silent(voice: Any) -> bool:
    """Whether not even its loudest half second is as loud as a voice."""
    import numpy as np

    step = RATE // 2
    parts = [voice[at : at + step] for at in range(0, max(len(voice), 1), step)]
    return max((float(np.sqrt(np.mean(p**2))) for p in parts if len(p)), default=0) < SILENCE


def window(voice: Any) -> int:
    """How much the model looks at, in steps of 20 ms. It is made for 30 seconds and takes the same
    time for a short sentence, unless it is told that the rest is empty."""
    return min(1500, len(voice) * 50 // RATE + 256)


def tidy(text: str) -> str:
    """Without notes such as [MUSIC] or (coughs), which nobody has said."""
    return " ".join(re.sub(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[♪♫]", " ", text).split())


def main() -> None:
    from pywhispercpp.model import Model

    answers = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # what the library prints must not get between the answers

    def answer(**values: Any) -> None:
        answers.write(json.dumps(values).encode() + b"\n")
        answers.flush()

    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    model = Model(
        sys.argv[1], n_threads=min(cores or 1, 8), redirect_whispercpp_logs_to=None,
        print_progress=False, print_realtime=False, no_context=True, suppress_nst=True,
    )  # fmt: skip
    answer(ready=True)
    while line := sys.stdin.buffer.readline():
        request = json.loads(line)
        data = sys.stdin.buffer.read(request["size"])
        try:
            voice = decode(data)
            parts = []
            if not is_silent(voice):
                language = request["language"] or "auto"
                parts = model.transcribe(voice, language=language, audio_ctx=window(voice))
            answer(text=tidy(" ".join(part.text for part in parts)))
        except Exception as error:
            answer(error=f"{type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
