"""Looks into a file, for the user to see it in Flow without downloading it.

Files come from anywhere, and what reads PDFs and pictures has had its share of holes. So this
runs in a process of its own, as a user that may read nothing else and has no network:

    python -m flow.sandbox.preview NAME FIRST_PAGE < file > answer.json
    python -m flow.sandbox.preview NAME rows < file > rows.json
"""

from __future__ import annotations

import base64
import csv
import io
import json
import re
import resource
import sys
import zipfile
from pathlib import PurePath
from typing import Any, BinaryIO

PAGES_AT_ONCE = 4
PAGE_WIDTH = 1100
PICTURE_SIZE = 1800
MOST_ROWS, MOST_COLUMNS, MOST_SHEETS = 300, 40, 12
MOST_TEXT = 200_000
CELL_SIZE = 300
WORK_ROWS, WORK_COLUMNS, WORK_CELL = 5_000, 60, 3_000  # of a table to do something for each row
MOST_MEMORY = 3 * 2**30
MOST_SECONDS = 25

PICTURES = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff", "ico", "avif"}
TABLES = {"csv", "tsv", "tab"}
SHEETS = {"xlsx", "xlsm", "xltx"}
PAGES = {"html", "htm"}


def kind_of(name: str) -> str:
    end = PurePath(name).suffix.lower().lstrip(".")
    if end == "pdf":
        return "pdf"
    for kind, ends in (("picture", PICTURES), ("table", TABLES), ("sheets", SHEETS)):
        if end in ends:
            return kind
    if end == "docx":
        return "document"
    if end == "zip":
        return "archive"
    return "markdown" if end in ("md", "markdown") else "text"


def look(name: str, file: BinaryIO, first: int = 0) -> dict[str, Any]:
    """What the interface can draw. {"kind": "none"}: nothing that would help."""
    match kind_of(name):
        case "pdf":
            return _pdf(file, first)
        case "picture":
            return _picture(file)
        case "table":
            return {"kind": "sheets", "sheets": [_csv(file.read())]}
        case "sheets":
            return _workbook(file)
        case "document":
            return _document(file)
        case "archive":
            with zipfile.ZipFile(file) as archive:
                rows = [["Name", "Size"], *([i.filename, i.file_size] for i in archive.infolist())]
            return {"kind": "sheets", "sheets": [_sheet("", rows)]}
        case kind:
            return _text(file, kind)


def _pdf(file: BinaryIO, first: int) -> dict[str, Any]:
    import pypdfium2

    document = pypdfium2.PdfDocument(file.read())
    pages = []
    for number in range(first, min(first + PAGES_AT_ONCE, len(document))):
        page = document[number]
        width, height = page.get_size()
        scale = min(PAGE_WIDTH / max(width, 1), 3 * PAGE_WIDTH / max(height, 1))
        pages.append(_encoded(page.render(scale=scale).to_pil()))
    return {"kind": "pictures", "pictures": pages, "first": first, "count": len(document)}


def _picture(file: BinaryIO) -> dict[str, Any]:
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = 120_000_000
    image = Image.open(file)
    size = f"{image.width} × {image.height}"
    image.draft("RGB", (PICTURE_SIZE, PICTURE_SIZE))
    image = ImageOps.exif_transpose(image)
    image.thumbnail((PICTURE_SIZE, PICTURE_SIZE))
    return {"kind": "pictures", "pictures": [_encoded(image)], "first": 0, "count": 1, "note": size}


def _encoded(image: Any) -> str:
    """As WebP, which also keeps what is see-through."""
    out = io.BytesIO()
    image.convert(
        "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
    ).save(out, "WEBP", quality=82, method=2)
    return base64.b64encode(out.getvalue()).decode()


def _csv(data: bytes) -> dict[str, Any]:
    text = _decoded(data[: 8 * MOST_TEXT])
    try:
        dialect: Any = csv.Sniffer().sniff(text[:20_000], ",;\t|")
    except csv.Error:
        dialect = "excel"
    rows = []
    for row in csv.reader(io.StringIO(text, newline=""), dialect):
        rows.append(row)
        if len(rows) > MOST_ROWS + 1:
            break
    more = len(data) > 8 * MOST_TEXT or len(rows) > MOST_ROWS
    return _sheet("", rows, None if not more else max(data.count(b"\n"), len(rows)))


def _workbook(file: BinaryIO) -> dict[str, Any]:
    from openpyxl import load_workbook

    # Shown are the results of formulas as they were saved, not the formulas.
    book = load_workbook(file, read_only=True, data_only=True)
    sheets = []
    for sheet in book.worksheets[:MOST_SHEETS]:
        rows = [
            list(row)
            for row in sheet.iter_rows(
                max_row=MOST_ROWS + 1, max_col=MOST_COLUMNS + 1, values_only=True
            )
        ]
        while rows and not any(cell not in (None, "") for cell in rows[-1]):
            rows.pop()
        sheets.append(_sheet(sheet.title, rows, sheet.max_row))
    return {"kind": "sheets", "sheets": sheets}


def _sheet(name: str, rows: list[list[Any]], count: int | None = None) -> dict[str, Any]:
    wide = max((len(row) for row in rows), default=0)
    shown = [[_cell(cell) for cell in row[:MOST_COLUMNS]] for row in rows[:MOST_ROWS]]
    return {
        "name": name, "rows": shown, "count": max(count or 0, len(rows)),
        "columns": wide, "cut": wide > MOST_COLUMNS,
    }  # fmt: skip


def _cell(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return "" if value is None else value
    if isinstance(value, float):
        return round(value, 10)
    if hasattr(value, "isoformat"):
        return value.isoformat(sep=" ") if hasattr(value, "hour") else value.isoformat()
    return str(value)[:CELL_SIZE]


# -- a table to work with ---------------------------------------------------------------------


def table(name: str, file: BinaryIO, head: str = "") -> dict[str, Any]:
    """Every row with the names of its columns: {"columns": […], "rows": [{…}], "cut": bool}.

    `head` says whether the first row has these names, "yes" or "no". Else it is a guess, and
    "head" in the answer tells which.
    """
    if kind_of(name) == "sheets":
        from openpyxl import load_workbook

        book = load_workbook(file, read_only=True, data_only=True)
        rows = [
            list(row)
            for row in book.worksheets[0].iter_rows(
                max_row=WORK_ROWS + 20, max_col=WORK_COLUMNS, values_only=True
            )
        ]
    else:
        text = _decoded(file.read())
        first = text[:20_000]
        try:
            dialect: Any = csv.Sniffer().sniff(first, ",;\t|")
        except csv.Error:  # one column, or none of the usual signs
            dialect = "excel" if "," in first else "excel-tab"
        if "\t" not in first and kind_of(name) == "text":  # a plain list: one thing on each line
            rows = [[line] for line in text.splitlines()]
        else:
            rows = list(csv.reader(io.StringIO(text, newline=""), dialect))
    rows = [[_value(cell) for cell in row[:WORK_COLUMNS]] for row in rows]
    rows = [row for row in rows if any(cell != "" for cell in row)]
    if not rows:
        return {"columns": [], "rows": [], "cut": False}
    has_names = len(rows) > 1 and (head == "yes" if head else _is_head(rows))
    first, body = (rows[0], rows[1:]) if has_names else ([], rows)
    names: list[str] = []
    for place in range(max(len(row) for row in rows)):
        given = " ".join(str(first[place]).split())[:80] if place < len(first) else ""
        title, again = given or ("Item" if len(rows[0]) < 2 else f"Column {place + 1}"), 2
        while title in names:
            title, again = f"{given or 'Column'} {again}", again + 1
        names.append(title)
    filled = [n for n in range(len(names)) if any(len(row) > n and row[n] != "" for row in rows)]
    found = [{names[n]: row[n] if n < len(row) else "" for n in filled} for row in body]
    return {
        "columns": [names[n] for n in filled], "rows": found[:WORK_ROWS],
        "cut": len(found) > WORK_ROWS, "head": has_names,
    }  # fmt: skip


# What a list of one column is often called, in the languages of the interface
HEADS = set(
    """
    of the a full and or der die das des de la le les du del della do da
    address app article author book brand city client code company companies contact country
    customer date domain e ean email event film firm flight game hotel id isbn item job keyword
    link location mail model movie name number order organisation organization package page part
    partner person phone place point product project question recipe reference repo repository
    restaurant search shop site sku software song store street supplier symbol task term ticker
    title tool topic url vendor webpage website word zip
    adresse artikel autor begriff betreff buch datum firma frage gerät kontakt kunde land
    lieferant marke nummer ort paket person produkt seite spiel stadt stichwort straße
    suchbegriff telefon thema titel unternehmen webseite wort
    bücher firmen fragen kunden länder namen nummern orte personen produkte städte
    stichwörter suchbegriffe themen webseiten wörter
    article auteur client entreprise fournisseur lien livre marque mot nom numéro page paquet
    pays personne produit projet question référence rue site société sujet terme titre ville
    artículo calle ciudad cliente correo dirección empresa enlace libro marca nombre número
    página país palabra paquete persona pregunta producto proveedor proyecto referencia sitio
    tema término título
    articolo azienda cliente città domanda fornitore indirizzo libro nome numero pacchetto
    pagina paese parola persona prodotto progetto riferimento sito società termine titolo via
    articoli aziende clienti domande fornitori indirizzi libri nomi numeri pagine paesi parole
    persone prodotti progetti siti termini titoli
    artigo cidade cliente empresa endereço fornecedor ligação livro marca morada nome número
    pacote página palavra país pergunta pessoa produto projeto referência rua site termo título
    """.split()
)


def _is_head(rows: list[list[Any]]) -> bool:
    """Whether the first row has the names of the columns, or is one like the others."""
    first = [cell for cell in rows[0] if cell != ""]
    data = re.compile(r"https?://|www\.|[\w.+-]+@[\w-]+\.|[\w-]+(\.[\w-]+)*\.[a-z]{2,}$|[-+]?\d")
    if len(rows) < 2 or any(not isinstance(c, str) or data.match(c.strip()) for c in first):
        return False
    if len(rows[0]) > 1:
        return True
    # Else it is the first thing in a list, such as "Apple Store".
    words = re.findall(r"[^\W\d_]+", first[0].lower())
    return bool(words) and all(w in HEADS or w.removesuffix("s") in HEADS for w in words)


def _value(cell: Any) -> Any:
    value = _cell(cell) if not isinstance(cell, str) else cell.strip()[:WORK_CELL]
    return value if value is not None else ""


def _document(file: BinaryIO) -> dict[str, Any]:
    """The words of a Word document, without its looks."""
    with zipfile.ZipFile(file) as archive, archive.open("word/document.xml") as part:
        xml = part.read(20 * MOST_TEXT).decode("utf-8", "replace")
    lines = []
    for paragraph in re.split(r"</w:p>", xml):
        text = re.sub(r"<w:tab/>|<w:br[^>]*>", " ", paragraph)
        text = "".join(re.findall(r"<w:t(?:\s[^>]*)?>([^<]*)</w:t>", text))
        lines.append(re.sub(r"&(lt|gt|amp|quot|apos);", _entity, text))
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return {"kind": "text", "text": text[:MOST_TEXT], "cut": len(text) > MOST_TEXT}


def _entity(found: re.Match[str]) -> str:
    return {"lt": "<", "gt": ">", "amp": "&", "quot": '"', "apos": "'"}[found[1]]


def _text(file: BinaryIO, kind: str) -> dict[str, Any]:
    data = file.read(4 * MOST_TEXT)
    if b"\0" in data[:4_000] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return {"kind": "none"}
    text = _decoded(data)
    return {"kind": kind, "text": text[:MOST_TEXT], "cut": len(text) > MOST_TEXT}


def _decoded(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError as error:
            if error.start > len(data) - 4:  # cut in the middle of a character
                return data[: error.start].decode(encoding)
    return data.decode("cp1252", "replace")


def main() -> None:
    from . import lockdown

    lockdown.apply()
    resource.setrlimit(resource.RLIMIT_CPU, (MOST_SECONDS, MOST_SECONDS))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (MOST_MEMORY, MOST_MEMORY))
    try:
        name, what = sys.argv[1:3]
        file = sys.stdin.buffer
        if what.startswith("rows:"):
            answer = table(name, io.BytesIO(file.read()), what.removeprefix("rows:"))
        else:
            answer = look(name, file, int(what))
    # Damaged, protected by a password, or something else than its name says
    except Exception as error:
        answer = {"kind": "none", "trouble": f"{type(error).__name__}: {error}"[:300]}
    json.dump(answer, sys.stdout)


if __name__ == "__main__":
    main()
