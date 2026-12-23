"""Turns speech into text. A process of its own, because it takes a lot of memory
that should be free again afterwards, and a processor that is too old for it ends it at once.

Each request is a line of JSON with the size of the sound, and then the sound. Each answer is a line
of JSON. The first one says that the model is loaded.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import sys
from typing import Any

RATE = 16_000  # what the models are made for
SILENCE = 0.004  # from here on it could be a voice. In silence, the models make up words.
FULL = 1500  # steps of 20 ms, the 30 seconds that the models are made for
BLOCK = 256  # how many of them the library puts into its memory at once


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
    """How much the model looks at, in steps of 20 ms. It takes as long for a short sentence as for
    30 seconds, unless it is told that the rest is empty.

    Always whole blocks: the library also looks at the rest of the last one, and what is there is
    left over from the recording before, whose words then turn up in this one."""
    steps = math.ceil(len(voice) * 50 / RATE)
    whole = math.ceil((steps + 200) / BLOCK) * BLOCK  # with some silence at the end
    return min(whole, FULL)


def tidy(text: str) -> str:
    """Without notes such as [MUSIC] or (coughs), which nobody has said.

    The model could be told not to write them (suppress_nst). It then writes a "Thank you." there,
    which nobody has said either, and which cannot be told from what somebody has."""
    return " ".join(re.sub(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[♪♫]", " ", text).split())


def main() -> None:
    from pywhispercpp.model import Model

    answers = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # what the library prints must not get between the answers

    def answer(**values: Any) -> None:
        answers.write(json.dumps(values).encode() + b"\n")
        answers.flush()

    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()

    def load() -> Any:
        return Model(
            sys.argv[1], n_threads=min(cores or 1, 8), redirect_whispercpp_logs_to=None,
            print_progress=False, print_realtime=False, no_context=True,
        )  # fmt: skip

    model, clean = load(), True
    answer(ready=True)
    while line := sys.stdin.buffer.readline():
        request = json.loads(line)
        data = sys.stdin.buffer.read(request["size"])
        try:
            voice = decode(data)
            parts = []
            if not is_silent(voice):
                language, size = request["language"] or "auto", window(voice)
                if size == FULL and not clean:  # no whole blocks, see window()
                    del model
                    model, clean = load(), True
                clean = clean and size == FULL
                parts = model.transcribe(voice, language=language, audio_ctx=size)
            answer(text=tidy(" ".join(part.text for part in parts)))
        except Exception as error:
            answer(error=f"{type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
