"""Hindi pages, read on our own server (bonus: handwritten Hindi documents).

The idea: translate, do not write a second parser. Tesseract's Hindi data reads the page, every known
Hindi label ('भर्ती की तारीख') is swapped for the English label our parser already knows ('Date of
admission'), and each word keeps its position on the page. After that classify_text() and parse_page()
work as for any English page, and the officer still gets a box around the source words.

Numbers get extra care, because a wrong digit changes money or a waiting period: a date is read in
several ways and trusted fully only when two readings agree. What stays unclear is marked with low
confidence, so the vision model (if one is configured) or an officer looks at it. Nothing is guessed.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import date
from difflib import SequenceMatcher
from functools import lru_cache

import numpy as np
import pytesseract
from PIL import Image

from .bill_table import remove_rules
from .classify import classify_text
from .ocr import Line, OcrPage, Word, ocr_image

DEVANAGARI = re.compile(r"[\u0900-\u097F]")
DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

# Hindi heading → the English words classify_text() looks for
HEADINGS = {
    "अंतिम बिल": "FINAL BILL", "बिल": "FINAL BILL", "डिस्चार्ज सारांश": "DISCHARGE SUMMARY", "छुट्टी सारांश": "DISCHARGE SUMMARY",
    "डिस्चार्ज समरी": "DISCHARGE SUMMARY", "पर्चा": "Rx prescription tab", "दवा का पर्चा": "Rx prescription tab",
    "अस्पताल में उपचार": "Course in hospital", "एमबीबीएस एमडी": "MBBS, MD", "एमबीबीएस": "MBBS",
}
# Hindi label → (kind of value, English label per document type; "*" fits every type)
LABELS = {
    "बिल संख्या": ("code", {"*": "Bill No"}), "बिल नंबर": ("code", {"*": "Bill No"}),
    "बिल दिनांक": ("date", {"*": "Bill Date"}), "बिल की तारीख": ("date", {"*": "Bill Date"}),
    "मरीज का नाम": ("name", {"bill": "Patient", "*": "Name"}), "रोगी का नाम": ("name", {"bill": "Patient", "*": "Name"}),
    "नाम": ("name", {"bill": "Patient", "*": "Name"}),
    "आयु लिंग": ("age_sex", {"*": "Age / Sex"}), "उम्र लिंग": ("age_sex", {"*": "Age / Sex"}),
    "आयु": ("age", {"*": "Age"}), "उम्र": ("age", {"*": "Age"}), "लिंग": ("sex", {"*": "Sex"}),
    "पॉलिसी संख्या": ("code", {"*": "Policy No"}), "पॉलिसी नंबर": ("code", {"*": "Policy No"}),
    "भर्ती दिनांक": ("date", {"bill": "Admitted", "*": "Date of admission"}),
    "भर्ती की तारीख": ("date", {"bill": "Admitted", "*": "Date of admission"}),
    "छुट्टी दिनांक": ("date", {"bill": "Discharged", "*": "Date of discharge"}),
    "छुट्टी की तारीख": ("date", {"bill": "Discharged", "*": "Date of discharge"}),
    "दिनांक": ("date", {"*": "Date"}), "तारीख": ("date", {"*": "Date"}),
    "रोग निदान": ("diagnosis", {"*": "Diagnosis"}), "निदान": ("diagnosis", {"*": "Diagnosis"}), "बीमारी": ("diagnosis", {"*": "Diagnosis"}),
    "प्रक्रिया": ("procedure", {"*": "Procedure"}), "ऑपरेशन": ("procedure", {"*": "Procedure"}),
    "इलाज करने वाले डॉक्टर": ("name", {"*": "Treating doctor"}), "डॉक्टर": ("name", {"*": "Treating doctor"}),
    "कमरा": ("room", {"*": "Room"}),
}
DIAGNOSES = {
    "डेंगू बुखार": "Dengue fever", "डेंगू": "Dengue fever", "टाइफाइड बुखार": "Typhoid fever", "टाइफाइड": "Typhoid fever",
    "मलेरिया": "Malaria", "निमोनिया": "Pneumonia", "मोतियाबिंद": "Cataract", "गुर्दे की पथरी": "Kidney stone", "पथरी": "Kidney stone",
    "अपेंडिसाइटिस": "Acute appendicitis", "हर्निया": "Inguinal hernia", "दस्त": "Gastroenteritis", "आंत्रशोथ": "Gastroenteritis",
    "अस्थमा": "Asthma", "दमा": "Asthma", "मधुमेह": "Type 2 diabetes", "दिल का दौरा": "Acute myocardial infarction",
    "सामान्य प्रसव": "Normal delivery", "पित्त की पथरी": "Gallstones", "मूत्र संक्रमण": "Urinary tract infection",
}
PROCEDURES = {"दवा से इलाज": "Medical management", "मोतियाबिंद ऑपरेशन": "Cataract surgery", "पथरी का ऑपरेशन": "Kidney stone surgery",
              "अपेंडिक्स ऑपरेशन": "Appendectomy", "हर्निया ऑपरेशन": "Hernia repair", "डायलिसिस": "Dialysis", "कीमोथेरेपी": "Chemotherapy"}
BILL_LINES = {
    "कमरा किराया": "Room rent", "नर्सिंग शुल्क": "Nursing charges", "डॉक्टर शुल्क": "Doctor visit charges", "सर्जन शुल्क": "Surgeon fees",
    "ऑपरेशन थिएटर शुल्क": "OT charges", "एनेस्थीसिया शुल्क": "Anaesthetist fees", "दवाइयाँ": "Pharmacy", "दवाइयां": "Pharmacy", "दवाएं": "Pharmacy",
    "जाँच": "Diagnostics", "जांच": "Diagnostics", "एक्स रे": "X-ray", "उपभोग्य सामग्री": "Consumables", "इम्प्लांट": "Implants",
    "दस्ताने": "Gloves", "प्रसाधन सामग्री": "Toiletries", "भर्ती किट": "Admission kit", "फाइल शुल्क": "Documentation charges",
    "परिचारक का भोजन": "Diet charges for attendant", "टेलीफोन शुल्क": "Telephone charges",
}
TABLE_HEAD = {"विवरण": "Particulars", "राशि": "Amount (Rs)", "रकम": "Amount (Rs)"}
TOTALS = {"कुल राशि": "TOTAL", "कुल योग": "TOTAL", "कुल": "TOTAL"}
WORDS = {"अस्पताल": "Hospital", "हॉस्पिटल": "Hospital", "क्लिनिक": "Clinic", "नर्सिंग": "Nursing", "होम": "Home", "डॉ": "Dr", "डॉक्टर": "Doctor", "डे": "day", "केयर": "care"}
ROOMS = {"सिंगल": "Single", "शेयर्ड": "Shared", "ट्विन": "Twin", "जनरल": "General", "प्राइवेट": "Private", "डीलक्स": "Deluxe", "आईसीयू": "ICU"}
NAMES = {"वर्मा": "Verma", "गीता": "Geeta", "मेनन": "Menon", "सिंह": "Singh", "चौहान": "Chauhan", "गुप्ता": "Gupta", "अय्यर": "Iyer",
         "पिल्लई": "Pillai", "नायर": "Nair", "रेड्डी": "Reddy", "राव": "Rao", "मिश्रा": "Mishra", "देवी": "Devi"}


@lru_cache(maxsize=1)
def available() -> bool:
    """Is the Hindi data installed? (The Docker image has it; a laptop may not.)"""
    try:
        return "hin" in pytesseract.get_languages(config="")
    except Exception:
        return False


# --------------------------------------------------------------------------- text helpers
def _key(text: str) -> str:
    """Compare Hindi words without the parts OCR drops most: dots, halant, visarga read for a colon."""
    t = re.sub(r"[\u093C\u094D\u0903\u200c\u200d]", "", text)
    t = t.replace("ँ", "ं").replace("ॉ", "ा").replace("ी", "ि").replace("ू", "ु")
    return re.sub(r"[^\u0904-\u0963a-zA-Z]", "", t)


def share_hindi(text: str) -> float:
    letters = [c for c in text if c.isalpha() or DEVANAGARI.match(c)]
    return sum(1 for c in letters if DEVANAGARI.match(c)) / len(letters) if len(letters) >= 25 else 0.0


def lookup(text: str, table: dict, floor: float = 0.72) -> tuple[str | None, float]:
    """The table entry closest to this Hindi text, or None when nothing is close."""
    k = _key(text)
    if len(k) < 2:
        return None, 0.0
    best, score = None, 0.0
    for hi in table:
        r = SequenceMatcher(None, k, _key(hi)).ratio()
        if r > score:
            best, score = hi, r
    return (best, score) if score >= floor else (None, score)


_C = dict(zip("कखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसह", ("k kh g gh n ch chh j jh n t th d dh n t th d dh n p ph b bh m y r l v sh sh s h").split()))
_V = {"अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o"}
_M = {"ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o"}


def transliterate(word: str) -> str:
    """'मोहन' → 'Mohan'. Good enough to compare with the English name on the ID card."""
    if word in NAMES:
        return NAMES[word]
    w = re.sub(r"[\u093C\u200c\u200d]", "", word)
    out: list[list] = []                       # [consonant, vowel or None when the 'a' is only implied]
    for ch in w:
        if ch in _C:
            out.append([_C[ch], None])
        elif ch in _M and out:
            out[-1][1] = _M[ch]
        elif ch == "्" and out:
            out[-1][1] = ""
        elif ch in _V:
            out.append(["", _V[ch]])
        elif ch in "ंँ" and out:
            out[-1][1] = (out[-1][1] or "a") + "n"
    n = len(out)
    text = ""
    for i, (c, v) in enumerate(out):
        if v is None:                          # the implied 'a' is silent at the end and before a last full syllable
            silent = i == n - 1 or (0 < i < n - 1 and out[i + 1][1] not in (None, "") and out[i - 1][1] != "")
            v = "" if silent else "a"
        text += c + v
    return text[:1].upper() + text[1:]


# --------------------------------------------------------------------------- numbers
_ISO, _DMY = re.compile(r"(?<!\d)(\d{4})[-./](\d{2})[-./](\d{2})(?!\d)"), re.compile(r"(?<!\d)(\d{2})[-./](\d{2})[-./](\d{4})(?!\d)")


def _date(text: str) -> str | None:
    """Strict on purpose: a date that lost a digit ('2026-2-0') is not repaired, it is refused."""
    t = text.translate(DIGITS).replace("|", "1").replace("I", "1").replace("l", "1").replace("O", "0").replace(" ", "")
    m = _ISO.search(t)
    parts = m.groups() if m else ((lambda g: (g[2], g[1], g[0]))(_DMY.search(t).groups()) if _DMY.search(t) else None)
    if not parts:
        return None
    try:
        d = date(*(int(p) for p in parts))
    except ValueError:
        return None
    return d.isoformat() if 1900 <= d.year <= 2035 else None


def _crop(img: Image.Image, words: list[Word], grow: float = 0.35) -> Image.Image:
    h = max(w.height for w in words)
    box = (max(0, min(w.left for w in words) - int(h * 0.6)), max(0, min(w.top for w in words) - int(h * grow)),
           min(img.width, max(w.right for w in words) + int(h * 0.8)), min(img.height, max(w.top + w.height for w in words) + int(h * grow)))
    c = img.crop(box)
    return c.resize((c.width * 2, c.height * 2), Image.LANCZOS)


def _readings(img: Image.Image, words: list[Word]) -> list[str]:
    crop, out = _crop(img, words), []
    for lang, extra in (("eng", "-c tessedit_char_whitelist=0123456789-/."), ("hin", ""), ("hin+eng", "")):
        try:
            out.append(pytesseract.image_to_string(crop, lang=lang, config=f"--psm 7 {extra}").strip())
        except pytesseract.TesseractError:
            pass
    return out


def read_date(img: Image.Image, words: list[Word], english: str) -> tuple[str | None, float]:
    """Every reading of the same spot votes. Two that agree: trusted. One alone: usable, but doubtful."""
    votes = Counter(d for d in (_date(t) for t in [" ".join(w.text for w in words), english, *_readings(img, words)]) if d)
    if not votes:
        return None, 0.0
    (best, n), rest = votes.most_common(1)[0], votes.most_common(2)[1:]
    if n >= 2 and (not rest or rest[0][1] < n):
        return best, 0.9
    return best, 0.4 if rest else 0.6


def _number(text: str) -> str:
    return text.translate(DIGITS)


# --------------------------------------------------------------------------- the translation
def _merge(words: list[Word], text: str, conf: float | None = None) -> Word:
    x0, y0 = min(w.left for w in words), min(w.top for w in words)
    c = sum(w.conf for w in words) / len(words) if conf is None else conf * 100
    return Word(text, c, x0, y0, max(w.right for w in words) - x0, max(w.top + w.height for w in words) - y0)


def _label(line: Line) -> tuple[str | None, int]:
    """Which known label does this line start with, and how many words does it take?"""
    best, used, score = None, 0, 0.0
    for n in range(1, min(6, len(line.words)) + 1):
        name, r = lookup(" ".join(w.text for w in line.words[:n]), LABELS, 0.74)
        ends = line.words[n - 1].text.rstrip().endswith((":", "ः", "："))
        if name and r + 0.04 * ends + 0.004 * n > score:
            best, used, score = name, n, r + 0.04 * ends + 0.004 * n
    return best, used


def _english_row(eng: OcrPage, words: list[Word]) -> str:
    cy, h, x0 = sum(w.cy for w in words) / len(words), max(w.height for w in words), min(w.left for w in words)
    return " ".join(w.text for w in sorted((w for w in eng.words if abs(w.cy - cy) < 0.7 * h and w.right > x0), key=lambda w: w.left))


def _value(kind: str, words: list[Word], img: Image.Image, eng: OcrPage) -> list[Word]:
    text = " ".join(w.text for w in words)
    if kind == "date":
        d, c = read_date(img, words, _english_row(eng, words))
        return [_merge(words, d or "?", 2 * c - 1 if d and c > 0.5 else 0.0)]
    if kind == "name":
        parts = [w for w in words if DEVANAGARI.search(w.text)]          # Latin bits here are misread Hindi
        name = " ".join(filter(None, (WORDS.get(k) or transliterate(k) for k in (re.sub(r"[^\u0900-\u0963]", "", w.text) for w in parts))))
        return [_merge(parts or words, name or "?", 0.5)]                # never strong enough to accuse someone of a wrong name
    if kind in ("diagnosis", "procedure"):
        table = DIAGNOSES if kind == "diagnosis" else PROCEDURES
        hit, r = lookup(text, table)
        return [_merge(words, table[hit] if hit else "?", r if hit else 0.0)]
    if kind in ("age", "sex", "age_sex"):
        letters = re.sub(r"[^\u0904-\u0963]", " ", text).split() or [""]
        sex = lookup(letters[-1], {"पुरुष": 1, "महिला": 1, "स्त्री": 1}, 0.6)[0]
        s = {"पुरुष": "M", "महिला": "F", "स्त्री": "F"}.get(sex, "")
        ages = Counter(m.group(1) for t in [text, _english_row(eng, words), *_readings(img, words[:1])]
                       if (m := re.match(r"\D{0,2}(\d{2})(?!\d)", _number(t))))
        age, n = ages.most_common(1)[0] if ages else ("", 0)
        out = {"age": age, "sex": s, "age_sex": f"{age} / {s}" if age and s else ""}[kind]
        return [_merge(words, out or "?", 0.8 if n >= 2 or kind == "sex" else 0.3)]
    if kind == "code":
        row = _english_row(eng, words)
        return [_merge(words, row if re.search(r"\d{3}", row) else _number(text))]
    if kind == "room":
        row, kind_word = _english_row(eng, words), next((ROOMS[h] for w in words if (h := lookup(w.text, ROOMS, 0.75)[0])), "")
        m = next((m for t in (row, _number(text)) if (m := re.search(r"([\d,]{4,})\s*/\s*\S{2,4}\s*[xX×*]\s*(\d{1,2})\b", t))), None)
        return [_merge(words, f"{kind_word or 'Single'} room @ Rs {m.group(1)}/day x {m.group(2)}" if m else "?")]
    return words


def _table_line(line: Line, floor: float = 0.6) -> Line | None:
    """A bill row or the total: Hindi words on the left, an amount on the right."""
    x1 = max(w.right for w in line.words)
    amount = [w for w in line.words if re.search(r"\d", w.text) and w.left > 0.5 * x1]
    left = [w for w in line.words if w not in amount and w.left < 0.5 * x1]
    if not left:
        return None
    text = " ".join(w.text for w in left)
    (total, t), (item, r) = lookup(text, TOTALS, 0.7), lookup(text, BILL_LINES, floor)
    if not total and not item:
        return None
    name, c = (TOTALS[total], t) if total and t >= r else (BILL_LINES[item], r)
    return Line([_merge(left, name, c)] + [Word(_number(w.text), w.conf, w.left, w.top, w.width, w.height) for w in amount])


def _table_head(line: Line) -> Line | None:
    if lookup(line.words[0].text, TABLE_HEAD, 0.75)[0] != "विवरण":
        return None
    return Line([_merge(line.words[:1], "Particulars")] + ([_merge(line.words[1:], "Amount (Rs)")] if len(line.words) > 1 else []))


def _labelled(line: Line, img: Image.Image, eng: OcrPage, doc_type: str) -> Line | None:
    label, used = _label(line)
    rest = line.words[used:] if label else []
    while rest and not re.search(r"[\w\u0900-\u097F]", rest[0].text):
        rest = rest[1:]
    if not rest:
        return None
    kind, names = LABELS[label]
    return Line([_merge(line.words[:used], names.get(doc_type) or names["*"], 0.95)] + _value(kind, rest, img, eng))


def _plain(line: Line) -> Line:
    """Running text: known words translated, the rest spelled in English letters."""
    words = []
    for w in line.words:
        bare = re.sub(r"[^\u0900-\u0963]", "", w.text)
        words.append(Word(WORDS.get(bare) or (transliterate(bare) if bare else _number(w.text)) or w.text, w.conf, w.left, w.top, w.width, w.height))
    return Line(words)


def translate(page: OcrPage, only_hindi: OcrPage, eng: OcrPage, img: Image.Image, doc_type: str = "*") -> OcrPage:
    """The page in the English words our parser knows, every word still at its place.
    A line that means nothing in the mixed reading is looked up again in the Hindi-only one."""
    out, in_table = [], False
    for line in page.lines:
        second = [ln for ln in only_hindi.lines if abs(sum(ln.bbox[1::2]) - sum(line.bbox[1::2])) < 0.8 * (line.bbox[3] - line.bbox[1])]
        done = None
        for ln in [line, *second[:1]]:
            if in_table:
                done = _table_line(ln)
            elif done := _table_head(ln):
                in_table = True
            else:
                heading, r = lookup(ln.text, HEADINGS, 0.75)
                done = _labelled(ln, img, eng, doc_type) or (Line([_merge(ln.words, HEADINGS[heading], r)]) if heading else None)
            if done:
                break
        if done and done.words[0].text == "TOTAL":
            in_table = False
        out.append(done or _plain(line))
    amounts = "".join(w.text for w in page.words if w.left > 0.55 * page.width and re.search(r"\d[,.]\d", w.text))
    hindi_digits = 5 * len(re.findall("[०-९]", amounts)) > len(re.findall(r"\d", amounts))      # \d counts both kinds
    return OcrPage(page.width, page.height, out, engine="tesseract-hin", digits="hin" if hindi_digits else "eng")


def without_lines(img: Image.Image) -> Image.Image:
    """Table rules touch the tall Hindi letters and swallow the heading and the total row. Only long rules go:
    every Hindi word carries its own line on top (the shirorekha), and that one must stay."""
    return Image.fromarray(remove_rules(np.array(img.convert("L")), shortest=0.4))


def read(img: Image.Image, eng: OcrPage) -> tuple[str, OcrPage] | None:
    """(the Hindi text, the same page in English words), or None when this is not a Hindi page."""
    if not available():
        return None
    page = ocr_image(clean := without_lines(img), lang="hin+eng")
    if share_hindi(page.text) < 0.4 or not any(_label(ln)[0] or lookup(ln.text, HEADINGS, 0.75)[0] for ln in page.lines):
        return None
    only_hindi = ocr_image(clean, lang="hin")
    english = translate(page, only_hindi, eng, img)
    if classify_text(english.text)[0] == "bill":          # a few labels have another English name on a bill
        english = translate(page, only_hindi, eng, img, "bill")
    return page.text, english
