# Changelog

## [Unreleased] — change request (unlocks 23 Dec, 10:00 IST)

*To be filled when the change request arrives: a new claim type and a new co-pay rule. Record what changed, why, the files touched, and the eval results before and after.*

## [1.0.0] — 21 Dec 2026

- Ingestion: PDF and photo rendering with deskew; local OCR with word boxes; page classification; template parsing; row-by-row bill table reader with checksum validation and guarded OCR repair.
- Adjudication: deterministic rules for clauses 3.1, 3.2, 4.1, 4.2, 4.3, 5.1, 5.2, 6.1 and the sum insured (1.3); per-line rounding matching the gold set.
- Fraud: duplicate_bill (across claims, by bill number and image hash), impossible_dates, total_mismatch, name_age_mismatch.
- Core: SOAP adapter with session refresh, retries, idempotent outbox, status reconcile; mock core for development. The real contract still needs checking with `scripts/probe_core.py`.
- Workbench: queue, source-linked fields with highlights, line-by-line reasons with clause text, approve/override with reason, audit trail, metrics, upload, document chat.
- Evals: gold set 20/20 decisions and payable amounts, field F1 1.0, ₹0 per claim (local OCR).
