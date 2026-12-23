# Starr Health Claims Copilot

A claims copilot for Starr Health: reads scanned claim documents (bills, discharge summaries, prescriptions, lab reports, member ID cards), computes the payable amount deterministically from the policy wording, and flags fraud signals for an officer to review.

Status: work in progress (Round 2, 21–27 Dec 2026).

## AI usage log

| Date | Tool | What it produced | What I checked or changed |
|---|---|---|---|
| 21 Dec | Claude (claude.ai) | Initial data analysis of the claims pack and first version of the ingestion, rules engine, fraud checks, SOAP adapter, API, workbench, tests, and evals | Reviewed setup guide and builder's handbook; ran the full reference test suite (24 passed) |
| 23 Dec | Antigravity (AI assistant) | Helped inspect local setup, initialize the repository, and stage the skeleton and ingestion modules | Verified `.gitignore` excludes `.env`/`.venv`, checked git status before committing, and ran tests |
