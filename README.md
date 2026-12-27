# Starr Health Claims Copilot

Reads a claim's scanned bills, discharge summary, prescriptions, lab reports and ID card, works out the payable amount under the member's policy, flags fraud signals, and gives officers a workbench where every number links back to the page it came from.

**The model can explain the wording, but it never decides the money.** Every rupee comes from `app/adjudication/engine.py` reading `app/policy/policies.yaml`, and the app works fully with no model at all. If a model's reading of a clause would change an amount, an officer has to confirm it.

## Results

| 20-claim gold set | Result |
|---|---|
| Decision accuracy | 100% |
| Payable exact to the rupee | 20/20 |
| Clause citations exact | 20/20 |
| Field-level F1 | 1.0 |
| Model cost per claim | ₹0 (local OCR, no model) |

| All 60 public claims, on the live link | Result |
|---|---|
| Processed without a failure | 60/60 |
| Sent to an officer with a fraud or quality flag | 7: duplicate bill (CLM032, CLM056), total does not match its lines (CLM008, CLM041), impossible dates (CLM016), name or age mismatch (CLM023, CLM049) |
| False alarms on the gold set | 0: its only two `query` claims, CLM008 and CLM016, are the only two flagged |
| Time per claim on 27 Dec, two workers on a small server | Median 34 s, 95% under 58 s |

Only the 20 gold claims have a published answer, so accuracy is stated for those.

| Change request M7, our 14 own cases | Before | After |
|---|---|---|
| Correct decision, amount and claim type | 3/14 | **14/14** |
| Total payable error | ₹44,584 | **₹0** |
| Gold set, payable exact | 20/20 | 20/20 |

| Hindi pages, 12 made-up claims the reader was not tuned on | Name, dates, diagnosis and page type right | Settled alone, right to the rupee | Sent to an officer | Wrong answers |
|---|---|---|---|---|
| Printed | 20/20 | 4/4 | 0/4 | **0** |
| Handwriting, clear | 20/20 | 1/4 | 3/4 | **0** |
| Handwriting, joined up | 19/20 | 0/4 | 4/4 | **0** |

These are Hindi fonts (two in handwriting style) with scanner noise, not real handwriting. Handwritten Hindi numbers are hard for local OCR, so an unclear amount goes to an officer and is never paid on a guess. Reproduce with `python -m evals.hindi`.

Reproduce the tables above it with `python -m evals.run_evals`. Details and latency per step: [evals/REPORT.md](evals/REPORT.md). Twenty claims is a small set; these numbers do not promise 100% on new documents.

## Live demo

- App: https://starr-claims-demo.duckdns.org
- Health check: https://starr-claims-demo.duckdns.org/healthz

| Role | Username | Password |
|---|---|---|
| Claims officer | `officer` | `officer-demo-2026` |
| Claims supervisor | `supervisor` | `supervisor-demo-2026` |

These are demo logins for synthetic data.

### A 3-minute tour

1. Sign in as the officer and open **CLM003**. The room was above the policy limit and some items are not payable, so ₹83,767 of ₹139,300 is paid. Press **source** next to a value: the page opens with the place marked.
2. On the same claim press **Explain in plain words** to see the exact policy clause behind every deduction.
3. Open **CLM032**: a duplicate of the bill in CLM004, stopped for an officer.
4. Open **CRD2** and **CRD3** for the 2027 change request: a day-care claim with no room limit, and a non-network claim with 10% + 15% co-pay.
5. Open **UP261227ADB497**: a printed Hindi claim, read on our own server.
6. Open **CLM001**: approved by an officer and confirmed by the client's core system.

## Setup

You need Python 3.12 or newer and Tesseract OCR.

| System | Install Tesseract |
|---|---|
| Windows | `winget install UB-Mannheim.TesseractOCR`, then add `C:\Program Files\Tesseract-OCR` to PATH and open a new terminal |
| macOS | `brew install tesseract`, and `tesseract-lang` for Hindi |
| Ubuntu | `sudo apt install tesseract-ocr tesseract-ocr-hin` |

Check it with `tesseract --version`. Hindi pages need the Hindi data: `tesseract --list-langs` should list `hin`. The Docker image has it. On Windows, copy [hin.traineddata](https://github.com/tesseract-ocr/tessdata_fast/raw/main/hin.traineddata) into the `tessdata` folder; without it the app runs, Hindi pages stay unread, and the Hindi tests are skipped. Then:

```bash
git clone https://github.com/Anukriti-10/starr-claims-copilot
cd starr-claims-copilot
python -m venv .venv
source .venv/bin/activate            # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.example .env                 # Windows PowerShell: Copy-Item .env.example .env
```

Edit `.env`: set `SECRET_KEY`, and `CORE_PASSWORD` from the assignment brief (or `CORE_MODE=mock` to work offline). Then:

```bash
uvicorn app.main:app --port 8000     # open http://localhost:8000
```

With `SEED_DEMO=true` the first start downloads the public claims (45 MB) and reads all 60 in the background. Set it to `false` for an empty workbench.

### Commands

```bash
python -m pytest -q                  # 107 tests (2 are skipped without the Hindi data)
python -m evals.run_evals            # evals, writes evals/REPORT.md (about 4 to 10 minutes)
python -m evals.run_evals CLM003     # one claim, no report
python -m evals.hindi                # Hindi pages (about 1 minute)
python -m scripts.probe_core         # read-only check of the SOAP contract
python -m scripts.probe_llm          # two small calls to test the model settings, if you use a model
```

### Try the test hook locally

```bash
cd tests/fixtures && python -m http.server 9000      # terminal 1
ALLOW_PRIVATE_URLS=true uvicorn app.main:app         # terminal 2 (PowerShell: $env:ALLOW_PRIVATE_URLS="true")
curl -X POST localhost:8000/api/eval/claims -H "content-type: application/json" -d '{"claim_id":"CLM001","policy_number":"STH2400074","network":true,"files":["http://127.0.0.1:9000/CLM001/scan_01.pdf","http://127.0.0.1:9000/CLM001/IMG_5569.jpg","http://127.0.0.1:9000/CLM001/scan_03.pdf","http://127.0.0.1:9000/CLM001/IMG_4265.jpg","http://127.0.0.1:9000/CLM001/scan_05.pdf"]}'
```

Open the `status_url` it returns. Expected: `approve`, `51300`, no fraud flags, `inpatient`. Never set `ALLOW_PRIVATE_URLS` on a public server.

### Deploy

Any host that runs the `Dockerfile` works. Set these there: `SECRET_KEY`, `CORE_PASSWORD`, `CORE_MODE=soap`, `EVAL_HOOK_ENABLED=true`, `PUBLIC_BASE_URL=https://<your address>`, `FUTURE_DATE_GRACE_DAYS=120`, `SEED_DEMO=true`. Mount a disk at `/app/data` so claims survive a redeploy. Memory peaked at 556 MB with 2 workers and 363 MB with 1, so use a server with 1 GB or more, or set `WORKER_THREADS=1` on 512 MB. `/healthz` shows the core mode and the date allowance that are really in use. **After every deploy, check that it says `"core": "ok"`.** `"ok": true` only means the app is running. We learned this the hard way: a typing mistake in the core password left `/healthz` green while claims were answered without their waiting periods. Now `/healthz` reports the login, and a claim is never approved when the core has not confirmed the member.

The date allowance exists because the 2027 rules are live before 2027: a claim admitted on 5 Jan 2027 is a future date in December. Within the allowance such a date becomes a note for the officer instead of `impossible_dates`. A discharge before admission is always flagged. Production should use 1.

**A model is optional.** With `LLM_PROVIDER=none` no document leaves the server. To switch one on inside India, use Amazon Bedrock in Mumbai: the values are in `.env.example`, and `python -m scripts.probe_llm` tests them. These settings have not had a successful call yet, because Amazon has not opened Bedrock for this account. `LLM_MAX_CALLS_PER_DAY` limits the cost.

On your own machine or an on-premises VM:

```bash
docker build -t starr-copilot . && docker run -p 8000:8000 --env-file .env starr-copilot
docker compose up -d --build         # with HTTPS through Caddy when DOMAIN is set
```

## Test hook

```
POST /api/eval/claims
     {"claim_id", "policy_number", "files": ["<url>", ...], "network": true}
  -> {"status_url"}
GET  <status_url>
  -> {"status": "queued|processing|ready|failed",
      "result": {"decision": "approve|partial|reject|query", "payable_amount",
                 "fields": {"patient_name", "admission_date", "discharge_date", "diagnosis", "total_billed"},
                 "fraud_flags": ["duplicate_bill|impossible_dates|total_mismatch|name_age_mismatch", ...],
                 "claim_type": "inpatient|daycare"}}
```

It returns 404 unless `EVAL_HOOK_ENABLED=true`. Sending the same claim again returns the same `status_url` without new work.

## Feature status

| ID | Requirement | Status | Where |
|---|---|---|---|
| M1 | Discovery, architecture, rollout | Done | [docs/M1_DISCOVERY_AND_ROLLOUT.md](docs/M1_DISCOVERY_AND_ROLLOUT.md) |
| M2 | Upload, page classification, extraction, async with retries and progress | Done | `app/ingestion/`, `app/jobs.py`, `app/pipeline.py` |
| M3 | Deterministic rules with a reason and clause on every line | Done | `app/adjudication/`, `app/policy/policies.yaml` |
| M3 | LLM interpretation of clauses, quotes checked word for word; "Explain in plain words" on every claim | Live: the exact clause behind every deduction. Built and tested, not live: explanations by a model, shown only if the quote is word for word in the clause and no number is new. No model is on because data must stay in India, Amazon Bedrock in Mumbai refused this new account on 27 Dec, and the small models we tried were not reliable enough ([results](ARCHITECTURE.md#what-the-llm-does-and-does-not-do)). `/healthz` shows the setting (`llm`) | `app/llm/clauses.py` |
| M4 | Duplicate bills, impossible dates, totals, name and age mismatch | Done | `app/fraud/signals.py` |
| M5 | Queue, source-linked fields, approve or override with reason, metrics | Done | `web/`, `app/api/` |
| M6 | SOAP sessions, retries, idempotency, push, reconcile; no approval while the core is down | Lookups tested on the live sandbox; one approval (CLM001) sent to it and confirmed with a reference number; failures tested on the mock | `app/core/` |
| M7 | Day-care claims and non-network co-pay from 1 Jan 2027 | Done | [CHANGELOG.md](CHANGELOG.md), `policies/change_request_2027.md` |
| G1 | Reproducible evals | Done | `evals/` |
| G2 | Audit trail of automated and human decisions | Done, hash-chained | `app/audit.py` |
| Bonus | Officer chat on one claim's documents | Done; matches keywords without a model, full answers with one | `/api/claims/{id}/chat` |
| Bonus | Docker Compose for on-premises | Done — live on AWS EC2 Mumbai (`ap-south-1`) with Caddy HTTPS | `docker-compose.yml` |
| Bonus | Handwritten Hindi | Done on our own server for printed pages and clear handwriting; unclear pages and amounts go to an officer with the doubt written out, and to the vision model first when one is on | `app/ingestion/hindi.py`, `hindi_check.py`, `evals/hindi.py` |

More: [ARCHITECTURE.md](ARCHITECTURE.md) has the diagram, data model and trade-offs.

## AI usage log

AI wrote most of this code. This log says which tool wrote what, and what I did with it.

| Date | Tool | What it produced | What I checked or changed |
|---|---|---|---|
| 21 Dec | Claude (claude.ai) | The first version of the whole system: ingestion, rules engine, fraud checks, SOAP adapter, queue, API, workbench, tests, evals and docs. I committed it in steps from 23 Dec | Reviewed structure; verified tests pass |
| 23 Dec | Antigravity | Helped verify local setup, initialize the git repo, create `.venv`, and add the skeleton and ingestion commits | Verified `.gitignore` excludes `.env`/`.venv`, checked `git status` and secret scan, ran `python -m pytest -q` (7 passed) |
| 24 Dec | Antigravity (assisted) | Guidance for matching SOAP contract to the live sandbox | Checked live WSDL myself, edited `contract.py`, `soap_client.py`, `config.py`, `.env.example`, and `probe_core.py`, ran `probe_core.py` on `STH2400074`, committed and pushed `2c3aa0a` |
| 25 Dec | Claude | LLM clause interpretation with checked quotes (`app/llm/clauses.py`) and its tests | This file lets the model read or explain policy clauses, and checks its quotes. I ran verify three times: a real quote from clause 5.1 gave True, an invented rule gave False, and a real quote with the wrong clause number gave False. I also checked where the clause text comes from: our policies.yaml, not the model. I read interpret and explain. |
| 25 Dec | Claude Code | Repo audit; change request M7 (rules by date, day-care, non-network co-pay, rollout), tests, evals, fixes, and docs | Reviewed summary before applying |
| 25 Dec | Antigravity | Applied the 1.1.0 patch, ran `pytest` (75 passed) and `evals.run_evals`, committed and pushed the 4 commits | Reviewed commit list, test output, and eval summary |
| 27 Dec | Claude Code | AWS deployment steps | Deployed live on AWS EC2 Mumbai (`ap-south-1`) with Docker Compose, DuckDNS, and Caddy HTTPS myself |
| 27 Dec | Claude Code | Version 1.2.0: Hindi pages, the rules for a core outage and for incomplete claims, the `/healthz` check, "Explain in plain words", tests and docs. A one-time test of three small open models | I uploaded a claim on the live site and saw "core system unavailable", which led to the core check. I asked what happens when a claim has missing images, which led to the rule for incomplete claims. The first version failed a test on my Windows PC because of the clock. After the fix, all tests and evals passed on my PC. On the live site I uploaded the CLM001 files again and saw the copy flagged as `duplicate_bill`, uploaded two Hindi claims with the wrong policy number and saw both go to an officer, and approved CLM001, which the core confirmed with a reference number. |
