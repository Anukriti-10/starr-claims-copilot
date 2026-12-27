# Architecture

## The flow

```mermaid
flowchart LR
  A[Claim files<br/>PDF scans, phone photos] --> B[Job queue<br/>retries, progress]
  B --> C[Render and clean pages<br/>deskew, crop]
  C --> D[Local OCR<br/>Tesseract, word boxes]
  D --> E[Classify page<br/>bill, discharge, Rx, ID, lab]
  D -->|Hindi page| HI[Hindi OCR<br/>labels swapped to English]
  HI --> E
  E --> F[Parse fields and bill table<br/>checksum against TOTAL]
  F -->|weak page only| V[Vision LLM<br/>optional]
  F --> G[Reconcile documents<br/>one view of the claim]
  V --> G
  G --> H[SOAP core adapter<br/>member, plan, SI, start date]
  H --> I[Fraud signals]
  I --> N[LLM reads clauses<br/>optional, quotes checked]
  N --> J[Rules engine<br/>version by admission date]
  J --> K[Decision + audit log]
  K --> L[Officer workbench]
  L -->|approve / override| M[Outbox to core<br/>idempotent push, reconcile]
```

## Components

| Part | File | Job |
|---|---|---|
| Render | `app/ingestion/render.py` | PDF to image at 180 DPI; photos cropped from background, deskewed, upscaled |
| OCR | `app/ingestion/ocr.py` | Tesseract with word boxes and confidences (boxes drive the source highlight) |
| Classify | `app/ingestion/classify.py` | Fuzzy keyword scoring into bill, discharge, prescription, ID, lab, other |
| Parse | `app/ingestion/parsers.py`, `bill_table.py` | Label → value by position; bill table read row by row with digit-only OCR and voting |
| Hindi | `app/ingestion/hindi.py`, `hindi_check.py` | Reads Hindi pages with local OCR, swaps known Hindi labels for the English ones the parser knows, and lists every doubt for the officer |
| Reconcile | `app/ingestion/reconcile.py` | Picks each field from the most reliable document; folds duplicate pages; keeps alternatives |
| Core adapter | `app/core/` | SOAP client (sessions, retries, idempotency), contract in one file, mock for dev |
| Fraud | `app/fraud/signals.py` | The four named flags, each with evidence |
| Bill digits | `app/ingestion/digits.py` | When a bill does not add up, compares doubtful digits with the page's own zeros |
| Claim type | `app/adjudication/claim_type.py` | Day-care or inpatient, from the discharge summary and the dates |
| Rules | `app/adjudication/engine.py`, `app/policy/policies.yaml` | Exact decimal arithmetic, one trace step per rule, clause per line, rules version by admission date |
| Clause reading | `app/llm/clauses.py` | Optional: the model answers three closed questions about the wording, and explains a finished decision in plain words; quotes and numbers are checked by code |
| Hospitals | `app/hospitals.py` | Network status somebody stated for a hospital, for claims that arrive without one |
| Rollout | `app/rollout.py` | At start-up, re-queues undecided claims that an older release handled under the wrong rules version |
| Queue | `app/jobs.py` | DB-backed jobs, atomic claim, exponential backoff, stale-job recovery, priorities |
| Audit | `app/audit.py` | Append-only, hash-chained events; `/api/audit/verify` checks the chain |
| Workbench | `web/` | Queue, document viewer with highlights, line-by-line reasons, review, metrics |

## Data model

| Table | Holds |
|---|---|
| `claims` | One row per claim: status, stage, progress, automated decision, officer decision, result (test-hook shape), detail (everything shown in the workbench) |
| `claim_files` | Uploaded or downloaded files, in order |
| `page_assets` | Page preview images, page type and OCR text (used by the chat) |
| `jobs` | Queue: kind, priority, attempts, run_after, lock time, last error |
| `bill_fingerprints` | Bill number, hospital, items total and image hash of every bill seen (duplicate detection) |
| `audit_events` | Actor, action, payload, previous hash, hash |
| `core_outbox` | Decision pushes with idempotency key, status and core reference |
| `hospitals` | Hospital name, in network or not, and who said so |
| `users` | Officer accounts (PBKDF2 hashes) |
| `llm_usage` | Tokens, ₹ cost and latency per model call |

## Rules that change by date

Change request M7 applies to admissions from 1 Jan 2027. `policies.yaml` lists `rule_versions`; `catalog.rules_for(admission_date)` picks one.

- **Why the admission date and not today's date:** the same claim must get the same answer whether it is processed today, retried tomorrow or re-checked in an audit. Today's date would change the payout of a 2026 claim still waiting in the queue on 1 January.
- **Why data and not an `if`:** the next policy year is one more entry in the file, with its own clause wording, and both versions can be tested side by side.
- **At a release:** queued claims pick the right version by themselves. Finished 2026 claims are never recalculated. Undecided 2027 claims finished by the old code are queued again. Officer decisions are never touched.
- **New tables, no migration:** the change adds one table (`hospitals`) and no columns, so it starts on an existing database.

## What the LLM does and does not do

**The model can explain the wording, but it never decides the money.** Every rupee comes from `engine.py` reading `policies.yaml`.

| Kept out of the LLM | Why |
|---|---|
| Arithmetic, caps, proportionate deduction, sub-limits, co-pay, rounding | Must be exact and repeatable; the regulator and the officer need the same answer every run |
| Day-care or inpatient, and the network co-pay | The client's test is exact words and dates; the change request asks for the rules engine, not a prompt |
| Waiting-period date maths | Date arithmetic is deterministic and auditable |
| Which clause applies | Encoded as rules with the clause text; a test proves every clause is verbatim in the PDF |
| The approve / partial / reject / query decision | A threshold and flags, written down and configurable |

| Given to the LLM (optional) | Guard |
|---|---|
| Reading a page local OCR could not | Only gaps are filled: an amount we read is never replaced. If the model filled in anything the payable amount depends on, the claim goes to an officer, who compares it with the page |
| Reading clause wording for a diagnosis or bill line the tables do not know | Closed answers; used only if the quote is word for word in that clause; shown on the claim; never overrides the tables. The claim is worked out with and without the reading: if the amount differs, an officer must confirm it and sees both |
| Spotting a possible exclusion (5.2) | Sends the claim to an officer; it never pays zero by itself |
| Explaining a finished decision in plain words | Runs after the engine is done. Shown only if the quote is word for word in the clause and every number is already in the clause or in the engine's result |
| Officer chat on one claim | Answers only from that claim's OCR text, with page citations |

Calls are limited per day (`LLM_MAX_CALLS_PER_DAY`), every call is metered in rupees, and if the model is down the claim is decided without it.

**We tested models before trusting one.** On 27 Dec we ran three small open models that could run on a server of our own, with the app's own code, on the 15 different deduction patterns found in the 60 public claims. This was a one-time test and is not part of `evals/`.

| Model | Explanations that passed the code's checks |
|---|---|
| Qwen 2.5 1.5B | 25 of 35 |
| Qwen 2.5 3B | 31 of 35 |
| Llama 3.2 3B | 31 of 35 |

But some that passed were wrong: one said clause 3.1 the wrong way round. The checks prove that a quote is real and that no number is new. They cannot prove the meaning. So the live link runs with no model, and before one is switched on, officers should review a sample of its explanations. This is also why a model can never change an amount without an officer.

## How an officer can trust a number

- **It shows where it was read.** Every extracted field and bill line opens its source page with the place marked. If two documents disagree, both values are shown.
- **It shows why.** Every bill line has a reason, and every deduction shows its clause and the amount before and after. A test checks that our clause text is word for word in the policy PDF.
- **It does not hide doubt.** A bill must add up. If something cannot be read or checked, the claim becomes a query and says what is missing.
- **It is the same every time.** Exact decimal arithmetic, with the rules version taken from the admission date. No model is part of the calculation.
- **It cannot be changed quietly.** An override needs a written reason. Automated and human decisions go into a hash-chained audit log, and `/api/audit/verify` checks the chain.

## Trade-offs

- **OCR first, LLM second.** Tesseract runs in our container: free, deterministic, and data stays on the server. On these documents a tuned OCR path with checksum validation reached 100% on the gold set. The vision model is a fallback for pages that fail validation. Cost: more code to maintain than a pure-LLM extractor.
- **Hindi: translate the labels, keep one parser.** A second parser for Hindi forms would double the code that touches money. Instead the Hindi words on a page are swapped for the English labels the parser knows, at the same position, so the source highlight still works. The cost: only the words in our lists are understood (about 20 illnesses and 20 bill lines), and anything else goes to an officer.
- **Hindi amounts must prove themselves.** A date counts fully only when two readings agree. A bill must add up, and at most one amount may be doubtful: with two, the errors can cancel out and the total still matches. A doubt becomes a question to an officer, never a fraud flag.
- **No core, no approval.** The policy start date is only in the core system. If the core does not answer or does not know the member, the claim becomes a query instead of being answered from the ID card. This was a real mistake on our first deploy day: see the changelog.
- **A check that could not run is a question.** Without a discharge summary, a readable diagnosis or the bill's total, some rules cannot be checked. `app/adjudication/complete.py` then makes the claim a query and names the missing part (policy clauses 7.1 and 7.2). A damaged file does not stop the other documents. A missing ID card is only a remark, because the core system confirms the member. Limit: a cut that hides nothing we need is not noticed.
- **Database queue instead of Celery/Redis.** One container is easier to keep up until 31 Jan, and the database already survives restarts. At 40,000 claims a month (about 1 a minute) this is ample. Swap path: replace `jobs.py` with SQS + a worker service; handlers stay the same.
- **SQLite by default.** Simple for the demo with a volume; set `DATABASE_URL` to Postgres for production (the code uses SQLAlchemy throughout).
- **Bill total uses the items, not the printed total.** When they differ, the items are what was itemised and the printed total is the suspicious part (gold set CLM008). The mismatch is raised as `total_mismatch`.
- **OCR repair is guarded.** If items do not match the total, the code tries known OCR failure modes (misread paise, a single misread digit) only on rows where OCR passes disagreed. A confidently read tampered total is never "repaired".
- **Approve threshold.** "Approve" when only non-payable items were removed and the member is paid at least 95% of the bill. The gold set approves at 98.5% (CLM017) and marks 90.9% as partial (CLM002). This threshold is a question for Starr (see M1).
- **Duplicate detection** compares only with claims received earlier: the first claim with a bill is the original. If a copy finishes before its original, it goes back in the queue once the original is known. A bill matches on its number, or on the same picture with the same amount and admission date. The picture alone is not enough: clean bills on one template look alike, and dialysis patients send the same amount every week.
- **A misread digit is corrected on evidence.** Tesseract can read a dotted zero as 9 with full confidence. Each page has many known zeros (every `.00`), so the doubtful digit is compared with those. On the public pack real zeros score 0.81 or more and other digits 0.69 or less.
- **Unknown network status is a question, not a guess.** Assuming "in network" would quietly overpay by 15%.
- **The audit chain takes a database lock before it reads the last hash.** Writers wait for each other for a moment; in return the chain cannot fork with several workers.

## Data residency

Documents, OCR, rules and the database all run inside one deployable (Docker), so the whole system can sit in an Indian region (AWS ap-south-1 Mumbai, Azure Central India) or on Starr's own servers. With `LLM_PROVIDER=none` no document leaves the server. If a model is used, point `LLM_BASE_URL` at an endpoint hosted in India (GPT-5.6 on Amazon Bedrock in Mumbai, Gemini on Vertex AI asia-south1, Azure OpenAI Central India, or a self-hosted model). Details are in M1.
