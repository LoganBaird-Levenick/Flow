"""What Flow says outside of its pages, such as on a phone, in the language of the user.

The code speaks English. static/languages/<code>.json has a translation of each text, under
"server". For the pages, words.js does the same in the browser. scripts/words.py finds the texts.
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

FOLDER = Path(__file__).parent / "static" / "languages"
GAP = re.compile(r"\{(\d)\}")


def known() -> list[str]:
    return ["en", *sorted(path.stem for path in FOLDER.glob("*.json"))]


@cache
def _texts(language: str) -> tuple[dict[str, str], list[tuple[re.Pattern[str], str]]]:
    if language not in known()[1:]:
        return {}, []
    texts = json.loads((FOLDER / f"{language}.json").read_text(encoding="utf-8"))["server"]
    patterns = [
        (re.compile("([^\0]*?)".join(map(re.escape, GAP.split(key)[::2]))), text)
        for key, text in sorted(texts.items(), key=lambda pair: -len(pair[0]))
        if GAP.search(key)
    ]
    return texts, patterns


def say(text: str, language: str) -> str:
    """Translate one of the texts of Flow. Anything else stays as it is."""
    texts, patterns = _texts(language)
    if text in texts:
        return texts[text]
    for pattern, translated in patterns:
        if found := pattern.fullmatch(text):
            values = [say(value, language) for value in found.groups()]
            return "".join(
                values[int(part)] if i % 2 else part for i, part in enumerate(GAP.split(translated))
            )
    return text
