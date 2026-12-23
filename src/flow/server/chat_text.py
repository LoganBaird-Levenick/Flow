"""An answer in Markdown as messages for Telegram, which knows a little HTML and no tables."""

from __future__ import annotations

from html import escape
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.token import Token

LONGEST = 3900  # of a message, in characters. Telegram takes 4096.
MARKS = {"strong": "b", "em": "i", "s": "s"}

reader = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")


def messages(markdown: str) -> list[str]:
    """The text, cut between paragraphs where it is too long for one message."""
    parts: list[str] = []
    for block in _blocks(reader.parse(markdown)):
        for piece in _fitting(block):
            if parts and len(parts[-1]) + len(piece) + 2 <= LONGEST:
                parts[-1] += "\n\n" + piece
            else:
                parts.append(piece)
    return parts


def _fitting(block: str) -> list[str]:
    if len(block) <= LONGEST:
        return [block]
    # Too long even alone. Cut at the ends of lines, and without marks, as they may be cut in two.
    plain, pieces = _without_marks(block), [""]
    for line in plain.splitlines(keepends=True):
        while line:
            room = LONGEST - len(pieces[-1])
            if len(line) > room and pieces[-1]:
                pieces.append("")
                continue
            pieces[-1], line = pieces[-1] + line[:room], line[room:]
    return [escape(piece, quote=False) for piece in _halved(pieces)]


def _halved(pieces: list[str]) -> list[str]:
    """Signs like < take more room once they are escaped."""
    fine: list[str] = []
    for piece in pieces:
        while len(escape(piece, quote=False)) > LONGEST:
            fine.append(piece[: LONGEST // 5])
            piece = piece[LONGEST // 5 :]
        fine.append(piece)
    return fine


def _without_marks(html: str) -> str:
    from html import unescape
    from re import sub

    return unescape(sub(r"<[^>]*>", "", html))


def _blocks(tokens: list[Token]) -> list[str]:
    """The paragraphs, lists, tables and so on, each as one piece of text."""
    blocks: list[str] = []
    at = 0
    while at < len(tokens):
        token = tokens[at]
        end = _end(tokens, at)
        inside = tokens[at + 1 : end]
        match token.type:
            case "heading_open":
                blocks.append(f"<b>{_inline(inside[0])}</b>")
            case "paragraph_open":
                blocks.append(_inline(inside[0]))
            case "bullet_list_open" | "ordered_list_open":
                blocks.append(_list(inside, token))
            case "blockquote_open":
                quoted = "\n".join(_blocks(inside)).replace("<blockquote>", "")
                blocks.append(f"<blockquote>{quoted.replace('</blockquote>', '')}</blockquote>")
            case "fence" | "code_block":
                blocks.append(f"<pre>{escape(token.content.rstrip(), quote=False)}</pre>")
            case "table_open":
                blocks.append(_table(inside))
            case "hr":
                blocks.append("———")
        at = end + 1
    return [block for block in blocks if block.strip()]


def _end(tokens: list[Token], at: int) -> int:
    """Where what begins at `at` ends."""
    depth = 0
    for index in range(at, len(tokens)):
        depth += tokens[index].nesting
        if depth == 0:
            return index
    return len(tokens) - 1


def _list(tokens: list[Token], opening: Token) -> str:
    numbered = opening.type == "ordered_list_open"
    number, at, items = int(opening.attrGet("start") or 1), 0, []
    while at < len(tokens):
        end = _end(tokens, at)
        text = "\n".join(_blocks(tokens[at + 1 : end])).replace("\n", "\n   ")
        items.append(f"{f'{number}.' if numbered else '•'} {text}")
        number, at = number + 1, end + 1
    return "\n".join(items)


def _table(tokens: list[Token]) -> str:
    """Each row on its own, with what the columns are called. A phone is too narrow for columns."""
    rows: list[list[str]] = []
    for index, token in enumerate(tokens):
        if token.type == "tr_open":
            rows.append([])
        elif token.type in ("th_open", "td_open"):
            rows[-1].append(_inline(tokens[index + 1]))
    head, *body = rows
    if not body:
        return " · ".join(head)
    told = []
    for first, *rest in body:
        named = zip(head[1:], rest, strict=False)
        facts = [f"{name}: {value}" if name else value for name, value in named if value]
        if len(head) == 2:
            told.append(f"<b>{first}</b>: {rest[0] if rest else ''}")
        else:
            told.append("\n".join([f"<b>{first}</b>", *facts]))
    return ("\n" if len(head) == 2 else "\n\n").join(told)


def _inline(token: Token) -> str:
    parts: list[Any] = []
    for child in token.children or []:
        name = child.type.removesuffix("_open").removesuffix("_close")
        if child.type == "text":
            parts.append(escape(child.content, quote=False))
        elif child.type == "code_inline":
            parts.append(f"<code>{escape(child.content, quote=False)}</code>")
        elif child.type in ("softbreak", "hardbreak"):
            parts.append("\n" if child.type == "hardbreak" else " ")
        elif name in MARKS:
            parts.append(f"<{'' if child.nesting > 0 else '/'}{MARKS[name]}>")
        elif child.type == "link_open":
            parts.append(f'<a href="{escape(str(child.attrGet("href") or ""))}">')
        elif child.type == "link_close":
            parts.append("</a>")
    return "".join(parts)
