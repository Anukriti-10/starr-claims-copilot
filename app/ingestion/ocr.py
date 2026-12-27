"""Local OCR with Tesseract, keeping word positions.

Why local OCR first: it runs inside our own server (data stays in India),
costs nothing per page and gives the same output every run. Positions let
the officer workbench draw a box around the exact words a field came from.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import pytesseract
from PIL import Image
from pytesseract import Output


@dataclass
class Word:
    text: str
    conf: float
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def cy(self) -> float:
        return self.top + self.height / 2


@dataclass
class Line:
    words: list[Word]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        x0 = min(w.left for w in self.words)
        y0 = min(w.top for w in self.words)
        x1 = max(w.right for w in self.words)
        y1 = max(w.top + w.height for w in self.words)
        return x0, y0, x1, y1


@dataclass
class OcrPage:
    width: int
    height: int
    lines: list[Line] = field(default_factory=list)
    engine: str = "tesseract"
    digits: str = "eng"               # "hin" when amounts are written ०१२३४५६७८९

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    @property
    def words(self) -> list[Word]:
        return [w for line in self.lines for w in line.words]

    @property
    def mean_conf(self) -> float:
        confs = [w.conf for w in self.words if w.conf >= 0]
        return sum(confs) / len(confs) if confs else 0.0


def ocr_image(img: Image.Image, psm: int = 4, lang: str = "eng") -> OcrPage:
    data = pytesseract.image_to_data(img, lang=lang, config=f"--psm {psm}", output_type=Output.DICT)
    groups: dict[tuple[int, int, int], list[Word]] = {}
    for i, raw in enumerate(data["text"]):
        text = raw.strip()
        if not text:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        groups.setdefault(key, []).append(
            Word(text, float(data["conf"][i]), data["left"][i], data["top"][i], data["width"][i], data["height"][i])
        )
    lines = [Line(sorted(ws, key=lambda w: w.left)) for _, ws in sorted(groups.items())]
    lines.sort(key=lambda ln: (ln.bbox[1], ln.bbox[0]))
    return OcrPage(img.size[0], img.size[1], lines)


MONEY_CHARS = "0123456789,."


def ocr_numbers(img: Image.Image) -> str:
    """OCR a crop that should only contain amounts (digit whitelist, one block)."""
    cfg = f"--psm 6 -c tessedit_char_whitelist={MONEY_CHARS}"
    return pytesseract.image_to_string(img, config=cfg)


_MONEY = re.compile(r"^\(?(?:Rs\.?|INR|₹)?\s*(\d{1,3}(?:[,\s]\d{2,3})*(?:\.\s?\d{1,2})?|\d+(?:\.\d{1,2})?)\)?$")


def parse_money(token: str) -> float | None:
    """'1,20,000.00' / '30, 000.00' / '4,800.0O' → float. None when not money."""
    t = token.strip().replace("O", "0").replace("o", "0")
    t = re.sub(r"(?<=\d)\s+(?=[\d.,])", "", t)
    t = re.sub(r"(?<=[.,])\s+(?=\d)", "", t)
    m = _MONEY.match(t)
    if not m:
        return None
    num = m.group(1).replace(",", "").replace(" ", "")
    try:
        return float(num)
    except ValueError:
        return None
