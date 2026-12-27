"""Read structured fields out of OCR'd hospital paperwork.

Every value we return carries Evidence: which file, which page and the
box on that page it was read from. The officer workbench uses this to
jump to the source and highlight it (requirement M5).

Every value also gets a confidence. Low confidence does not mean wrong;
it means "a human or the vision model should look". The pipeline uses
these numbers to decide whether to escalate a page.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date
from difflib import SequenceMatcher
from typing import Any

from PIL import Image

from .bill_table import read_amount, read_table, repair_to_total
from .digits import SURELY_ZERO, reread_rows
from .ocr import Line, OcrPage, Word, ocr_image, ocr_numbers, parse_money


# --------------------------------------------------------------------------- data shapes
@dataclass
class Evidence:
    file_index: int
    page_index: int
    bbox: list[float] | None = None   # [x0, y0, x1, y1] as fractions of the page (0-1)
    text: str = ""                    # what was actually read there


@dataclass
class Field:
    value: Any
    confidence: float
    evidence: Evidence
    method: str = "ocr"


@dataclass
class LineItem:
    description: str
    amount: float
    confidence: float
    evidence: Evidence
    category: str | None = None       # filled later by adjudication.categorize
    method: str = "ocr"


@dataclass
class PageExtraction:
    file_index: int
    page_index: int
    doc_type: str
    type_confidence: float
    fields: dict[str, Field] = field(default_factory=dict)
    line_items: list[LineItem] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    text: str = ""
    engine: str = "tesseract"
    language: str = "en"             # "hi": read through hindi.py

    def get(self, name: str) -> Any:
        f = self.fields.get(name)
        return f.value if f else None

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- label tables
LABELS: dict[str, dict[str, list[str]]] = {
    "bill": {
        "bill_no": ["bill no"],
        "bill_date": ["bill date"],
        "patient_name": ["patient"],
        "age_sex": ["age / sex", "age/sex", "age sex"],
        "policy_number": ["policy no"],
        "admission_date": ["admitted"],
        "discharge_date": ["discharged"],
        "room": ["room"],
    },
    "discharge": {
        "patient_name": ["name"],
        "age": ["age"],
        "sex": ["sex"],
        "ip_no": ["ip no"],
        "admission_date": ["date of admission"],
        "discharge_date": ["date of discharge"],
        "diagnosis": ["diagnosis"],
        "procedure": ["procedure"],
        "doctor": ["treating doctor"],
    },
    "id": {
        "member_name": ["member"],
        "policy_number": ["policy no"],
        "plan": ["plan"],
        "dob": ["dob", "date of birth"],
        "sum_insured": ["sum insured"],
    },
    "lab": {"patient_name": ["patient"], "collected_date": ["collected"]},
    "prescription": {"patient_name": ["name"], "rx_date": ["date"]},
}

PLANS = ["Starr Smart Health", "Starr Family Floater", "Starr Senior Care"]

# Small ICD-10 table: lets us repair OCR'd diagnosis text from the code.
ICD10 = {
    "A90": "Dengue fever", "A01.0": "Typhoid fever", "J18.9": "Pneumonia", "K35.80": "Acute appendicitis",
    "K35.8": "Acute appendicitis", "S52.5": "Fracture of radius", "S52.50": "Fracture of radius",
    "H25.9": "Cataract", "H26.9": "Cataract", "K40.9": "Inguinal hernia", "N20.0": "Kidney stone",
    "M17.9": "Osteoarthritis of knee", "I21.9": "Acute myocardial infarction", "E11.9": "Type 2 diabetes",
    "O80": "Normal delivery", "K80.20": "Gallstones", "J45.909": "Asthma", "N39.0": "Urinary tract infection",
}
KNOWN_DIAGNOSES = sorted(set(ICD10.values()) | {"Malaria", "Gastroenteritis", "Hysterectomy", "Knee replacement"})


# --------------------------------------------------------------------------- helpers
def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _bbox(words: list[Word], page: OcrPage) -> list[float] | None:
    if not words:
        return None
    x0 = min(w.left for w in words) / page.width
    y0 = min(w.top for w in words) / page.height
    x1 = max(w.right for w in words) / page.width
    y1 = max(w.top + w.height for w in words) / page.height
    return [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]


def _conf(words: list[Word]) -> float:
    cs = [max(0.0, w.conf) / 100 for w in words]
    return round(sum(cs) / len(cs), 3) if cs else 0.0


def _match_label(line: Line, variants: list[str]) -> int | None:
    """If the line starts with one of the label variants, return how many words the label uses."""
    words = line.words
    # tolerate one junk token before the label ('|', '_', '~', ':' and similar)
    offsets = [0, 1] if len(words) > 1 and len(_norm(words[0].text)) <= 1 else [0]
    for off in offsets:
        acc = ""
        for i in range(off, min(len(words), off + 5)):
            acc += _norm(words[i].text)
            for v in variants:
                nv = _norm(v)
                if not acc:
                    continue
                # exact prefix, or a close fuzzy match of the whole label
                if acc == nv or (len(nv) >= 4 and SequenceMatcher(None, acc, nv).ratio() >= 0.84):
                    return i + 1
                if acc.startswith(nv) and len(acc) - len(nv) <= 1:
                    return i + 1
    return None


def _same_row_words(page: OcrPage, ref: Line, after_x: int) -> list[Word]:
    x0, y0, x1, y1 = ref.bbox
    cy, h = (y0 + y1) / 2, (y1 - y0) or 20
    return sorted(
        [w for w in page.words if abs(w.cy - cy) < 0.6 * h and w.left > after_x],
        key=lambda w: w.left,
    )


def find_value(page: OcrPage, variants: list[str], stop_labels: list[str]) -> tuple[str, list[Word]] | None:
    """Text to the right of a label on the same visual row.

    stop_labels are other labels that may share the row (e.g. 'Collected:' on a lab report).
    """
    for line in page.lines:
        n = _match_label(line, variants)
        if n is None:
            continue
        rest = line.words[n:]
        if not rest or not "".join(w.text for w in rest).strip(":;|_-. "):
            label_right = line.words[n - 1].right
            rest = _same_row_words(page, line, label_right)
        # cut at the next known label on the row
        cut = len(rest)
        for i in range(len(rest)):
            probe = Line(rest[i:])
            if _match_label(probe, stop_labels) is not None:
                cut = i
                break
        rest = rest[:cut]
        text = " ".join(w.text for w in rest).strip(" :;|_-~")
        if text:
            return text, rest
    return None


# --------------------------------------------------------------------------- value normalisers
_DATE = re.compile(r"(\d{4})\s*[-./]\s*(\d{1,2})\s*[-./]\s*(\d{1,2})")


def norm_date(text: str) -> tuple[str | None, float]:
    t = text.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")
    m = _DATE.search(t)
    if not m:
        return None, 0.0
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    penalty = 0.0
    if not 1900 <= y <= 2035:
        # OCR often turns the leading 2 into 3 ('3026'); repair but trust it less
        for fixed in (int("2" + m.group(1)[1:]), int("1" + m.group(1)[1:])):
            if 1900 <= fixed <= 2035:
                y, penalty = fixed, 0.35
                break
        else:
            return None, 0.0
    try:
        return date(y, mo, d).isoformat(), 1.0 - penalty
    except ValueError:
        return None, 0.0


def norm_name(text: str) -> tuple[str | None, float]:
    tokens = [re.sub(r"[^A-Za-z.'-]", "", t) for t in text.split()]
    tokens = [t for t in tokens if len(t.strip(".'-")) >= 2]
    # sans-serif capital I and small l look the same; a name never starts with a small l
    tokens = ["I" + t[1:] if t[0] == "l" and len(t) > 1 and t[1].islower() else t for t in tokens]
    if not tokens:
        return None, 0.0
    name = " ".join(t[0].upper() + t[1:].lower() if t.isupper() or t.islower() else t for t in tokens[:4])
    return name, 1.0


def norm_policy(text: str) -> tuple[str | None, float]:
    t = text.upper().replace(" ", "")
    t = re.sub(r"^[5$]TH", "STH", t)
    m = re.search(r"STH[0-9O]{7}", t)
    if not m:
        return None, 0.0
    return m.group(0).replace("O", "0"), 1.0


def norm_age_sex(text: str) -> tuple[dict | None, float]:
    t = text.upper().replace("$", "5").replace("S", "5") if re.search(r"\d", text) else text.upper()
    m = re.search(r"(\d{1,3})\s*[/7|I1]?\s*([MF])\b", t)
    if not m:
        return None, 0.0
    age_txt, sex = m.group(1), m.group(2)
    conf = 1.0
    age = int(age_txt)
    if age > 110 and len(age_txt) == 3:           # '357M' = '35/M' with the slash read as 7
        age, conf = int(age_txt[:2]), 0.5
    if "/" not in text:
        conf = min(conf, 0.7)
    return {"age": age, "sex": sex}, conf


def norm_age(text: str) -> tuple[int | None, float]:
    m = re.search(r"(\d{1,3})", text.replace("O", "0"))
    if not m:
        return None, 0.0
    age = int(m.group(1))
    return (age, 1.0) if 0 < age < 111 else (None, 0.0)


def norm_plan(text: str) -> tuple[str | None, float]:
    best, score = None, 0.0
    for p in PLANS:
        r = SequenceMatcher(None, _norm(p), _norm(text)[: len(_norm(p)) + 3]).ratio()
        if r > score:
            best, score = p, r
    return (best, round(score, 2)) if score >= 0.6 else (None, 0.0)


def norm_money_text(text: str) -> tuple[float | None, float]:
    m = re.search(r"([\d][\d,\s.]*\d)", text)
    if not m:
        return None, 0.0
    v = parse_money(m.group(1))
    return (v, 1.0) if v is not None else (None, 0.0)


def norm_diagnosis(text: str) -> tuple[dict | None, float]:
    icd = None
    m = re.search(r"\(\s*([A-Z][0-9OIl]{2}(?:\.[0-9OIl]{1,3})?)\s*\)?", text)
    if m:
        icd = m.group(1).replace("O", "0").replace("I", "1").replace("l", "1")
        text = text[: m.start()]
    name = re.sub(r"[^A-Za-z '\-]", " ", text)
    name = " ".join(name.split()).strip(" -")
    conf = 0.9
    # repair with the ICD code, else snap to a known diagnosis when very close
    if icd and icd in ICD10:
        canonical = ICD10[icd]
        if not name or SequenceMatcher(None, name.lower(), canonical.lower()).ratio() > 0.6:
            name, conf = canonical, 1.0
    elif name:
        best = max(KNOWN_DIAGNOSES, key=lambda d: SequenceMatcher(None, name.lower(), d.lower()).ratio())
        if SequenceMatcher(None, name.lower(), best.lower()).ratio() > 0.85:
            name, conf = best, 0.95
    if not name:
        return None, 0.0
    return {"name": name[0].upper() + name[1:], "icd10": icd}, conf


_ROOM = re.compile(r"(ICU|single|twin|shared|general|deluxe|private|suite)[^@]*@\s*(?:Rs\.?|INR)?\s*([\d,\s]+)\s*/\s*day\s*[xX×*]\s*(\d+)", re.I)


def norm_room(text: str) -> tuple[dict | None, float]:
    m = _ROOM.search(text.replace("O", "0"))
    if not m:
        return None, 0.0
    kind = "icu" if m.group(1).upper() == "ICU" else "normal"
    rate = parse_money(m.group(2).strip())
    if rate is None:
        return None, 0.0
    return {"room_type": kind, "label": m.group(1).title(), "rate_per_day": rate, "days": int(m.group(3))}, 1.0


NORMALISERS = {
    "bill_date": norm_date, "admission_date": norm_date, "discharge_date": norm_date, "dob": norm_date,
    "collected_date": norm_date, "rx_date": norm_date,
    "patient_name": norm_name, "member_name": norm_name,
    "policy_number": norm_policy, "age_sex": norm_age_sex, "age": norm_age, "plan": norm_plan,
    "sum_insured": norm_money_text, "diagnosis": norm_diagnosis, "room": norm_room,
}


# --------------------------------------------------------------------------- main entry points
def parse_page(page: OcrPage, image: Image.Image, doc_type: str, type_conf: float,
               file_index: int, page_index: int) -> PageExtraction:
    out = PageExtraction(file_index, page_index, doc_type, type_conf, text=page.text)
    labels = LABELS.get(doc_type, {})
    all_variants = [v for vs in labels.values() for v in vs]
    for name, variants in labels.items():
        stops = [v for v in all_variants if v not in variants]
        found = find_value(page, variants, stops)
        if not found:
            continue
        raw, words = found
        norm = NORMALISERS.get(name)
        value, c = norm(raw) if norm else (raw.strip(), 0.9)
        if value is None:
            out.issues.append(f"unreadable:{name}")
            continue
        conf = round(c * (0.5 + 0.5 * _conf(words)), 3)
        out.fields[name] = Field(value, conf, Evidence(file_index, page_index, _bbox(words, page), raw))

    if page.lines:
        header = page.lines[0]
        out.fields["header"] = Field(header.text.strip(" |:"), _conf(header.words),
                                     Evidence(file_index, page_index, _bbox(header.words, page), header.text))
    if doc_type == "id" and "plan" not in out.fields:     # label lost on a photo: look for a plan name anywhere
        for line in page.lines:
            v, c = norm_plan(re.sub(r"^[^A-Za-z]+", "", line.text.split(":")[-1]))
            if v and c >= 0.75:
                out.fields["plan"] = Field(v, round(c * 0.9, 3), Evidence(file_index, page_index, _bbox(line.words, page), line.text))
                break
    if doc_type == "prescription":
        for line in page.lines[:3]:
            if re.search(r"\bdr\b", line.text.lower()):
                out.fields["doctor"] = Field(line.text.strip(" |:-"), _conf(line.words),
                                             Evidence(file_index, page_index, _bbox(line.words, page), line.text))
                break
    if doc_type == "bill":
        _parse_bill_items(page, image, out, file_index, page_index)
    return out


def _is_total_line(line: Line) -> bool:
    words = [_norm(w.text) for w in line.words[:3]]
    return any(w in ("total", "tota", "totai", "grandtotal", "nettotal", "totalamount") for w in words)


def _money_runs(words: list[Word], min_x: float) -> list[tuple[float, list[Word]]]:
    """Join tokens like '30,' '000.00' that OCR split, then parse them as money."""
    right = sorted([w for w in words if w.left >= min_x], key=lambda w: (round(w.cy / 12), w.left))
    runs: list[list[Word]] = []
    for w in right:
        if runs and abs(runs[-1][-1].cy - w.cy) < 0.5 * max(w.height, 10) and w.left - runs[-1][-1].right < 2.5 * w.height:
            runs[-1].append(w)
        else:
            runs.append([w])
    out = []
    for run in runs:
        v = parse_money("".join(x.text for x in run))
        if v is not None and v >= 0:
            out.append((v, run))
    return out


def _parse_bill_items(page: OcrPage, image: Image.Image, out: PageExtraction, fi: int, pi: int) -> None:
    lines = page.lines
    header_idx = next((i for i, ln in enumerate(lines)
                       if "particulars" in _norm(ln.text) or "amountrs" in _norm(ln.text)), None)
    if header_idx is None:
        out.issues.append("line_items_not_found")
        return
    hdr = lines[header_idx]
    hh = max(10, hdr.bbox[3] - hdr.bbox[1])
    near = [ln for ln in lines if abs(ln.bbox[1] - hdr.bbox[1]) < 3 * hh]
    part_words = [w for ln in near for w in ln.words if "particular" in w.text.lower()]
    amt_words = [w for ln in near for w in ln.words if w.left > page.width * 0.45 and re.search(r"amount|\(rs", w.text.lower())]
    label_top = (max(w.top + w.height for w in part_words) if part_words else hdr.bbox[3]) + 2
    amount_top = (max(w.top + w.height for w in amt_words) if amt_words else hdr.bbox[3]) + 2

    total_idx = next((i for i, ln in enumerate(lines) if i > header_idx and _is_total_line(ln)), None)
    if total_idx is not None:
        tl = lines[total_idx]
        bottom = tl.bbox[3] + 2 * hh
    else:
        sig = next((ln for ln in lines[header_idx:] if "authoris" in ln.text.lower() or "signatory" in ln.text.lower()), None)
        bottom = sig.bbox[1] - 4 if sig else lines[-1].bbox[3]
        out.issues.append("total_label_unreadable")

    region = [w for w in page.words if label_top < w.top < bottom]
    money_words = [w for w in region if w.left > page.width * 0.45 and parse_money(w.text) is not None]
    amount_x0 = int(min((w.left for w in money_words), default=page.width * 0.6) - 0.04 * page.width)
    label_x0 = int(max(0, min((ln.bbox[0] for ln in lines[header_idx:header_idx + 4]), default=0) - 0.01 * page.width))
    rows, total = read_table(image, int(label_top), int(amount_top), int(bottom), amount_x0, label_x0, page.digits)

    def frac(b):
        return [round(b[0] / page.width, 4), round(b[1] / page.height, 4), round(b[2] / page.width, 4), round(b[3] / page.height, 4)]

    # Tesseract usually prints 'Room rent 30,000.00' as one line. When a line's money token sits in
    # this row's amount band, its left-hand words are the row's description (robust to row offsets).
    for r in rows:
        a0, a1 = r["amount_band"]
        for ln in lines[header_idx + 1:]:
            money = [w for w in ln.words if w.left >= amount_x0 and (parse_money(w.text) is not None or page.engine == "tesseract-hin")]
            if not money or not (a0 - 6 <= money[0].cy <= a1 + 6):
                continue
            left = [w for w in ln.words if w.right <= r["label_x1"] and parse_money(w.text) is None]
            text = _clean_desc(" ".join(w.text for w in left))
            if re.search(r"[A-Za-z]{3,}", text) and not re.match(r"(?i)tota", text):
                r["description"] = text
            break
    rows = [r for r in rows if not re.match(r"(?i)^\W*tota", r["description"] or "")]

    # if the items do not add up, check whether OCR noise explains the gap before calling it tampering
    if rows and total:
        _settle_amounts(rows, total, out)
    if total:
        out.fields["total"] = Field(total["amount"], total["conf"], Evidence(fi, pi, frac(total["bbox_px"]), total["raw"]))
    for r in rows:
        desc = _clean_desc(r["description"]) or "Unlabelled item"
        conf = r["conf"] if r["description"] else r["conf"] * 0.5
        out.line_items.append(LineItem(desc, r["amount"], round(conf, 3), Evidence(fi, pi, frac(r["bbox_px"]), f"{desc} {r['raw']}")))
    if not out.line_items:
        out.issues.append("line_items_not_found")


def _settle_amounts(rows: list[dict], total: dict, out: PageExtraction) -> None:
    """Items and total disagree: a misread digit, or a tampered bill? Evidence first, arithmetic second.
    1. compare doubtful digits with the page's own zeros (digits.py), items and total alike;
    2. the older repair: other OCR readings of a row, only where the passes disagreed.
    Whatever is left is a real mismatch and the fraud check reports it."""
    def adds_up(items, tot):
        return abs(sum(items) - tot) < 0.5

    def accept(items, tot, how):
        for r, a in zip(rows, items):
            if r["amount"] != a:
                r["amount"], r["conf"] = a, min(r["conf"], 0.8)
        if total["amount"] != tot:
            total["amount"], total["conf"] = tot, min(total["conf"], 0.8)
        out.issues.append(f"ocr_repaired:{how}")

    amounts = [r["amount"] for r in rows]
    if adds_up(amounts, total["amount"]):
        return
    seen = [(f"{r['amount']:,.2f}", r["glyphs"]) for r in rows] + [(f"{total['amount']:,.2f}", total["glyphs"])]
    second = reread_rows(seen)
    if second and adds_up(second[:-1], second[-1]):
        return accept(second[:-1], second[-1], "zero_read_as_other_digit")
    fixed = repair_to_total(amounts, [r["alternatives"] for r in rows], total["amount"], [r["conf"] for r in rows])
    if fixed:
        return accept(fixed[0], total["amount"], fixed[1])
    sure = reread_rows(seen, SURELY_ZERO)
    if sure and sure != amounts + [total["amount"]]:       # still a mismatch, but pay on the right amounts
        accept(sure[:-1], sure[-1], "zero_read_as_other_digit_total_still_differs")


def _pair_rows(label_rows, amounts):
    """Pair each amount with the label on (nearly) the same row; fall back to order."""
    if len(label_rows) == len(amounts):
        return list(zip(label_rows, amounts))
    pairs, used = [], set()
    for amount, aws in amounts:
        cy = sum(w.cy for w in aws) / len(aws)
        best = min(((abs(sum(w.cy for w in r) / len(r) - cy), i) for i, r in enumerate(label_rows) if i not in used),
                   default=None)
        if best and best[0] < 2.0 * aws[0].height:
            used.add(best[1])
            pairs.append((label_rows[best[1]], (amount, aws)))
    return pairs


def _clean_desc(text: str) -> str:
    t = re.sub(r"[^A-Za-z0-9 /&().,'-]", " ", text)
    t = " ".join(t.split()).strip(" .,-")
    return t[:1].upper() + t[1:] if t else t
