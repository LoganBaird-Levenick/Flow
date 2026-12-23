"""Amounts of money, as they are written on web pages."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

SIGNS = {
    "€": "EUR", "$": "USD", "US$": "USD", "£": "GBP", "¥": "JPY", "₹": "INR", "₩": "KRW",
    "₺": "TRY", "₽": "RUB", "₴": "UAH", "₪": "ILS", "฿": "THB", "R$": "BRL", "CA$": "CAD",
    "C$": "CAD", "A$": "AUD", "AU$": "AUD", "NZ$": "NZD", "HK$": "HKD", "S$": "SGD", "MX$": "MXN",
    "zł": "PLN", "Kč": "CZK", "Ft": "HUF", "lei": "RON", "Fr": "CHF", "Fr.": "CHF", "kr": "SEK",
}  # fmt: skip
CODES = (
    "EUR", "USD", "GBP", "CHF", "JPY", "CAD", "AUD", "NZD", "SEK", "NOK", "DKK", "PLN", "CZK",
    "HUF", "RON", "BRL", "INR", "TRY", "ZAR", "MXN", "CNY", "HKD", "SGD", "KRW", "ILS", "THB",
    "UAH", "RUB",
)  # fmt: skip
SHOWN = {code: sign for sign, code in reversed(SIGNS.items()) if len(sign) == 1}  # €, $, £ …

UNIT = "|".join(re.escape(unit) for unit in sorted((*SIGNS, *CODES), key=len, reverse=True))
NUMBER = r"\d{1,3}(?:[ \u00a0\u202f'’.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
AMOUNT = re.compile(
    rf"(?<![\w$])(?P<before>{UNIT})[ \u00a0\u202f]?(?P<first>{NUMBER})(?![\d])"
    rf"|(?<![\d.,])(?P<second>{NUMBER})(?:[.,]?[–—-]+)?[ \u00a0\u202f]?(?P<after>{UNIT})(?!\w)"
)
PLAIN = re.compile(rf"[~≈<>]?\s*([-−+]?)\s*({NUMBER})\s*(%|°?[A-Za-zµ]{{0,4}}[²³]?)")
# Next to one of these words stands what has to be paid in the end.
TOTAL = re.compile(
    r"\b(total|amount due|to pay|you pay|balance due|due today|sum"
    r"|gesamt\w*|summe|end(betrag|summe|preis)|zu zahlen\w*|zahlbetrag|rechnungsbetrag"
    r"|montant|à payer|somme|importe|a pagar|totale|da pagare|totaal\w*|te betalen"
    r"|razem|suma|do zapłaty|łącznie|totalt|summa|att betala)\b|合計|总计|總計|합계",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str

    def __str__(self) -> str:
        number = f"{self.amount:,.2f}".removesuffix(".00")
        sign = SHOWN.get(self.currency)
        return f"{sign}{number}" if sign else f"{number} {self.currency}"

    def plain(self) -> str:
        """How it is saved."""
        return f"{self.amount.normalize():f} {self.currency}"


def to_number(text: str) -> Decimal:
    """1,299.00 and 1.299,00 are the same. What is after the last sign tells which it is."""
    text = re.sub(r"[ \u00a0\u202f'’]", "", text)
    if match := re.fullmatch(r"([\d.,]*\d)[.,](\d{1,2})", text):
        return Decimal(f"{re.sub(r'[.,]', '', match[1])}.{match[2]}")
    return Decimal(re.sub(r"[.,]", "", text))


def find(text: str) -> list[Money]:
    """All amounts in a text."""
    found = []
    for match in AMOUNT.finditer(text):
        unit = match["before"] or match["after"]
        found.append(Money(to_number(match["first"] or match["second"]), SIGNS.get(unit, unit)))
    return found


def number(value: Any) -> tuple[float, str] | None:
    """The number that a value is, with its unit: "€420.00", "160 cm", 12, "4,5 %"."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value), ""
    if not isinstance(value, str) or len(value) > 60:
        return None
    text = value.strip()
    found = find(text)
    if len(found) == 1 and len(re.sub(r"[\W\d_]", "", text)) <= 16:
        return float(found[0].amount), SHOWN.get(found[0].currency, found[0].currency)
    if match := PLAIN.fullmatch(text):
        amount = float(to_number(match[2]))
        return -amount if match[1] in ("-", "−") else amount, match[3]
    return None


def largest(amounts: Iterable[Money]) -> Money | None:
    """The highest one, in the currency that comes first. Others cannot be compared."""
    amounts = list(amounts)
    same = [one for one in amounts if one.currency == amounts[0].currency]
    return max(same, key=lambda one: one.amount) if same else None


def price(label: str, levels: Sequence[Sequence[Sequence[str]]]) -> tuple[Money | None, bool]:
    """What a click costs, as far as the page says it, and whether that is a certain total.

    `levels` are the lines with amounts around the button, from close to far, each with the line
    before it: "Total" and its amount often stand in lines of their own.
    """
    if own := largest(find(label)):
        return own, True
    for level in levels:
        totals = [
            amount for before, line in level
            for amount in find(line)
            if TOTAL.search(line) or (TOTAL.search(before) and not re.search(r"[^\W\d_]{4}", line))
        ]  # fmt: skip
        if totals:
            return largest(totals), True
    for level in levels:
        if amounts := [amount for _, line in level for amount in find(line)]:
            return largest(amounts), False
    return None, False


def parse(text: str) -> Money | None:
    """A limit that somebody typed: 50 €, EUR 50, $20."""
    found = find(text.strip())
    return found[0] if len(found) == 1 and found[0].amount > 0 else None
