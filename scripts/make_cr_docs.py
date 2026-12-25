"""Draw the synthetic documents for the change-request evals (evals/cr_cases.json, "documents").

    python -m scripts.make_cr_docs --font /path/to/Sans.ttf --bold /path/to/Sans-Bold.ttf
Same layout as the public claims pack; every person, hospital and amount is made up. The PDFs are
committed under tests/fixtures/cr/, so this only needs to run when a case changes.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
W, H, M = 1240, 1700, 100


def page(blocks, reg, bold) -> Image.Image:
    im = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(im)
    f = {k: ImageFont.truetype(p, s) for k, (p, s) in {"t": (bold, 38), "h": (bold, 29), "b": (bold, 24), "n": (reg, 24), "s": (reg, 20)}.items()}
    y = 90
    for kind, *v in blocks:
        if kind in ("t", "h", "s", "n"):
            d.text((M, y), v[0], 20, font=f[kind]); y += {"t": 58, "h": 54, "s": 48, "n": 36}[kind]
        elif kind == "kv":
            d.text((M, y), v[0] + ":", 20, font=f["b"]); d.text((M + 260, y), v[1], 20, font=f["n"]); y += 38
        elif kind == "row":
            d.text((M, y), v[0], 20, font=f["b" if v[2] else "n"]); d.text((W - M - 40, y), v[1], 20, font=f["b" if v[2] else "n"], anchor="ra"); y += 38
        elif kind == "line":
            d.line((M, y + 6, W - M, y + 6), 60, 2); y += 20
        elif kind == "gap":
            y += v[0]
    return im


def documents(c: dict) -> dict[str, list]:
    p, m = c["patient"], c["hospital"]
    total = sum(a for _, a in c["items"])
    bill = [("t", m), ("s", "Pune  |  GSTIN 27AAACS0000Q1Z5"), ("h", "FINAL BILL / INVOICE"), ("kv", "Bill No", c["bill_no"]),
            ("kv", "Bill Date", c["discharge"]), ("kv", "Patient", p["name"]), ("kv", "Age / Sex", f"{p['age']} / {p['sex']}"),
            ("kv", "Policy No", c["policy_number"]), ("kv", "Admitted", c["admission"]), ("kv", "Discharged", c["discharge"])]
    if c.get("room"):
        bill.append(("kv", "Room", c["room"]))
    bill += [("gap", 14), ("line",), ("row", "Particulars", "Amount (Rs)", True)]
    bill += [("row", n, f"{a:,.2f}", False) for n, a in c["items"]] + [("line",), ("row", "TOTAL", f"{total:,.2f}", True), ("gap", 50), ("s", "Authorised signatory")]
    summary = [("t", m), ("h", "DISCHARGE SUMMARY"), ("kv", "Name", p["name"]), ("kv", "Age", f"{p['age']} years"), ("kv", "Sex", p["sex"]),
               ("kv", "IP No", "IP" + c["bill_no"][-5:] + "0"), ("kv", "Date of admission", c["admission"]), ("kv", "Date of discharge", c["discharge"]),
               ("kv", "Diagnosis", c["diagnosis"]), ("kv", "Procedure", c["procedure"]), ("kv", "Treating doctor", "Dr. S. Kapoor"),
               ("gap", 24), ("h", "Course in hospital:")] + [("n", s) for s in c["course"]]
    card = [("t", "STARR HEALTH INSURANCE"), ("kv", "Member", p["name"]), ("kv", "Policy No", c["policy_number"]), ("kv", "Plan", c["plan"]),
            ("kv", "DOB", p["dob"]), ("kv", "Sum insured", f"Rs {c['sum_insured']:,}")]
    return {"bill": bill, "discharge": summary, "id": card}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--font", required=True)
    ap.add_argument("--bold", required=True)
    a = ap.parse_args()
    for c in json.loads((ROOT / "evals" / "cr_cases.json").read_text())["documents"]:
        out = ROOT / "tests" / "fixtures" / "cr" / c["claim_id"]
        out.mkdir(parents=True, exist_ok=True)
        for name, blocks in documents(c).items():
            page(blocks, a.font, a.bold).save(out / f"{name}.pdf", "PDF", resolution=150, quality=80)
        print(out)
