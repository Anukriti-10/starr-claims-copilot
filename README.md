# Starr Health Claims Copilot

A claims copilot for Starr Health: reads scanned claim documents (bills, discharge summaries, prescriptions, lab reports, member ID cards), computes the payable amount deterministically from the policy wording, and flags fraud signals for an officer to review.

Status: work in progress (Round 2, 21–27 Dec 2026).

## AI usage log

| Date | Tool | What it produced | What I checked or changed |
|---|---|---|---|
| 21 Dec | Claude (claude.ai) | First version of the ingestion pipeline (`app/ingestion/`) and OCR repair tests (`tests/test_ocr_repair.py`) | Reviewed structure; verified tests pass |
| 23 Dec | Antigravity | Helped verify local setup, initialize the git repo, create `.venv`, and add the skeleton and ingestion commits | Verified `.gitignore` excludes `.env`/`.venv`, checked `git status` and secret scan, ran `python -m pytest -q` (7 passed) |
