"""Everything that routines have ever reported: kept on disk, as lines for a chart, as a table."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from .money import number

LARGEST = 20_000_000  # bytes for one routine. Then the older half goes
MOST_LINES = 8  # in a chart. More could not be told apart
MOST_POINTS = 400
# What tells rows apart, best first.
KEYS = ("id", "url", "link", "href", "sku", "name", "title", "product", "company")
NAMES = ("title", "name", "product", "company")
NOT_ON_A_SHEET = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
CELL_SIZE = 32_000  # Excel takes 32,767 characters


class History:
    """One file for each routine, with one line for each run."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _file(self, id: str) -> Path:
        return self.root / f"{id}.history.jsonl"

    def add(self, id: str, entry: dict[str, Any], before: Any) -> None:
        """`before` is the value of the last run. What has stayed the same is not written again."""
        if entry.get("value") is not None and entry["value"] == before:
            entry = {k: v for k, v in entry.items() if k != "value"} | {"same": True}
        file = self._file(id)
        with file.open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if file.stat().st_size > LARGEST:
            entries = list(self.read(id))
            self.write(id, entries[len(entries) // 2 :])

    def write(self, id: str, entries: list[dict[str, Any]]) -> None:
        partial = self._file(id).with_suffix(".part")
        partial.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))
        partial.replace(self._file(id))

    def read(self, id: str, since: float = 0) -> Iterator[dict[str, Any]]:
        """Oldest first, each with its value."""
        value = None
        try:
            lines = self._file(id).read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:  # written while the power went out
                continue
            if entry.pop("same", False):
                entry["value"] = value
            value = entry.get("value", value)
            if entry["time"] >= since:
                yield entry

    def delete(self, id: str) -> None:
        self._file(id).unlink(missing_ok=True)


# -- numbers in it ----------------------------------------------------------------------------


def key_of(rows: list[Any]) -> str | None:
    """The column that tells rows apart, if there is one."""
    if not rows or not all(isinstance(row, dict) for row in rows):
        return None
    for wanted in KEYS:
        key = next((k for k in rows[0] if k.lower() == wanted), None)
        if key and all(row.get(key) not in (None, "") for row in rows):
            if len({str(row[key]) for row in rows}) == len(rows):
                return key
    return None


def _name(row: dict[str, Any], key: str) -> str:
    for wanted in NAMES:
        name = next((k for k in row if k.lower() == wanted), None)
        if name and row[name]:
            return str(row[name])[:80]
    return str(row[key])[:80]


def _readings(value: Any) -> Iterator[tuple[str, str, str, float, str]]:
    """All numbers in a value: the field, what tells the line from others, its name, …"""
    if isinstance(value, list):
        if key := key_of(value):
            for row in value:
                for name, item in row.items():
                    if name != key and (read := number(item)):
                        yield name, str(row[key]), _name(row, key), *read
        yield "", "", "", float(len(value)), ""
    elif isinstance(value, dict):
        for name, item in value.items():
            if read := number(item):
                yield name, "", name, *read
    elif read := number(value):
        yield "value", "", "", *read


def series(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What can be drawn over time, one chart for each field. The most telling one first."""
    charts: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if entry.get("value") is None:
            continue
        for field, id, name, amount, unit in _readings(entry["value"]):
            chart = charts.setdefault(field, {"field": field, "unit": unit, "lines": {}})
            line = chart["lines"].setdefault(id, {"name": name, "points": []})
            line["name"] = name
            line["points"].append([entry["time"], amount])
    result = []
    for chart in charts.values():
        # Those that are there now, and after them those that were there last.
        lines = sorted(chart["lines"].values(), key=lambda one: -one["points"][-1][0])
        moves = any(len({amount for _, amount in line["points"]}) > 1 for line in lines)
        if chart["field"] == "" and not moves:
            continue  # always ten rows: that is not worth a chart
        shown = [one | {"points": _thinned(one["points"])} for one in lines[:MOST_LINES]]
        result.append(chart | {"lines": shown, "more": len(lines) - len(shown), "moves": moves})
    result.sort(key=lambda one: (not one["moves"], one["field"] == ""))
    return [one for one in result if any(len(line["points"]) > 1 for line in one["lines"])]


def _thinned(points: list[list[float]]) -> list[list[float]]:
    """Only where something changes, and if that is still too much, the ends of each stretch."""
    kept = [
        point for i, point in enumerate(points)
        if i in (0, len(points) - 1)
        or point[1] != points[i - 1][1] or point[1] != points[i + 1][1]
    ]  # fmt: skip
    if len(kept) <= MOST_POINTS:
        return kept
    size = len(kept) / (MOST_POINTS // 2)
    result = []
    for n in range(MOST_POINTS // 2):
        part = kept[int(n * size) : int((n + 1) * size)]
        result += sorted({min(map(tuple, part), key=lambda p: p[1]),
                          max(map(tuple, part), key=lambda p: p[1])})  # fmt: skip
    return [list(point) for point in result]


# -- as a table -------------------------------------------------------------------------------


def as_rows(entries: list[dict[str, Any]], zone: str) -> list[list[Any]]:
    """One line for each run, or for each entry of a list, below the names of the columns."""
    names: dict[str, None] = {}
    lines = []
    for entry in entries:
        at = datetime.fromtimestamp(entry["time"], ZoneInfo(zone)).replace(tzinfo=None)
        value = entry["value"] if entry.get("value") is not None else entry.get("text")
        for row in value if isinstance(value, list) and value else [value]:
            line = row if isinstance(row, dict) else {"Result": row}
            names |= dict.fromkeys(line)
            lines.append((at, line))
    return [["Time", *names], *([at, *(line.get(n) for n in names)] for at, line in lines)]


def _plain(item: Any) -> Any:
    if item is None or isinstance(item, (str, int, float, datetime)):
        return item
    return json.dumps(item, ensure_ascii=False)


def as_csv(rows: list[list[Any]]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    for row in rows:
        cells = []
        for item in map(_plain, row):
            if isinstance(item, datetime):
                item = item.isoformat(" ", "seconds")
            elif (
                isinstance(item, str)
                and item[:1] in ("=", "+", "-", "@", "\t")
                and not number(item)
            ):
                item = f"'{item}"  # a page must not get a formula into the user's spreadsheet
            cells.append(item)
        writer.writerow(cells)
    return b"\xef\xbb\xbf" + out.getvalue().encode()  # so that Excel reads it as UTF-8


SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
KIND = "application/vnd.openxmlformats-officedocument.spreadsheetml"
PARTS = {
    "[Content_Types].xml": f'<Types xmlns="{PACKAGE}/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
    'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
    f'<Override PartName="/xl/workbook.xml" ContentType="{KIND}.sheet.main+xml"/>'
    f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{KIND}.worksheet+xml"/>'
    f'<Override PartName="/xl/styles.xml" ContentType="{KIND}.styles+xml"/></Types>',
    "_rels/.rels": f'<Relationships xmlns="{PACKAGE}/relationships"><Relationship Id="rId1" '
    f'Type="{OFFICE}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
    "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{PACKAGE}/relationships">'
    f'<Relationship Id="rId1" Type="{OFFICE}/worksheet" Target="worksheets/sheet1.xml"/>'
    f'<Relationship Id="rId2" Type="{OFFICE}/styles" Target="styles.xml"/></Relationships>',
    "xl/workbook.xml": f'<workbook xmlns="{SHEET}/main" xmlns:r="{OFFICE}"><sheets>'
    '<sheet name="Results" sheetId="1" r:id="rId1"/></sheets></workbook>',
    # Three looks for cells: plain, bold for the first row, and a date with its time.
    "xl/styles.xml": f'<styleSheet xmlns="{SHEET}/main"><numFmts count="1">'
    '<numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd\\ hh:mm"/></numFmts><fonts count="2">'
    '<font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/>'
    '<name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill '
    'patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
    '<cellXfs count="3"><xf xfId="0"/><xf fontId="1" applyFont="1" xfId="0"/>'
    '<xf numFmtId="164" applyNumberFormat="1" xfId="0"/></cellXfs></styleSheet>',
}  # fmt: skip


def as_xlsx(rows: list[list[Any]]) -> bytes:
    """A small Excel file. This needs no library, as there is one sheet and no formula in it."""
    lines = []
    for number_, row in enumerate(rows):
        cells = []
        for item in map(_plain, row):
            style = ' s="1"' if number_ == 0 else ""
            if isinstance(item, datetime):
                days = (item - datetime(1899, 12, 30)).total_seconds() / 86400
                cells.append(f'<c s="2"><v>{days:.8f}</v></c>')
            elif isinstance(item, (int, float)) and not isinstance(item, bool):
                cells.append(f"<c{style}><v>{item}</v></c>")
            elif item is None or item == "":
                cells.append("<c/>")
            else:
                text = escape(NOT_ON_A_SHEET.sub("", str(item))[:CELL_SIZE])
                cells.append(
                    f'<c{style} t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
                )
        lines.append(f"<row>{''.join(cells)}</row>")
    widths = "".join(f'<col min="{n}" max="{n}" width="22" customWidth="1"/>'
                     for n in range(1, len(rows[0]) + 1))  # fmt: skip
    sheet = (
        f'<worksheet xmlns="{SHEET}/main"><sheetViews><sheetView workbookViewId="0"><pane '
        'ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView>'
        f"</sheetViews><cols>{widths}</cols><sheetData>{''.join(lines)}</sheetData></worksheet>"
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        for name, text in PARTS.items():
            package.writestr(name, XML + text)
        package.writestr("xl/worksheets/sheet1.xml", XML + sheet)
    return out.getvalue()
