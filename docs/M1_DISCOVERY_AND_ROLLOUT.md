# M1: Discovery, architecture and rollout plan

## The problem in Starr's numbers

Starr processes 40,000 claims a month, about 1,300 a day (1,800 a working day, at 22 days). Each claim is 10 to 40 pages that an officer reads, checks against policy rules and decides. Turnaround is 4 days and the regulator wants it faster. The core system is a legacy SOAP service, data must stay in India, and scope will change mid-week.

## Discovery: questions for week one

| Area | Question | Why it matters |
|---|---|---|
| Decisions | When is a claim "approve" rather than "partial" if only non-payables are removed? (We assumed 95% paid) | Sets the threshold in `policies.yaml` |
| Decisions | Should fraud signals block payment of the undisputed part, or only route to an officer? | Today every signal routes to `query` with the amount computed |
| Policy | Are sub-limits per eye or per claim when both eyes are treated? | Engine assumes one eye unless the summary says both |
| Policy | Is the sum insured remaining (after earlier claims this year) available from the core? | Today we cap at the full sum insured |
| Policy | From 2027, who keeps the list of network hospitals, and how do we get updates? | Today we only know what the claim or an officer says |
| Policy | Should a same-day stay before 1 Jan 2027 be reported as day-care? (We say inpatient) | The new claim type starts with the new policy year |
| Policy | When will the policy wordings include the 2027 changes? | Until then we cite the change request |
| Core | Full WSDL, rate limits, session length, whether submits are idempotent on their side | Adapter design |
| Core | Who owns the core system and how do we get a test window? | Integration risk |
| Ops | How do claims arrive today (email, TPA portal, scan desk)? | Ingestion entry point |
| Ops | Which officers join the pilot, and what does a good day look like for them? | Success metrics |
| Compliance | IRDAI and DPDP Act obligations on health data, retention period, audit expectations | Residency and audit design |

## Architecture

See [ARCHITECTURE.md](../ARCHITECTURE.md). In short: local OCR and a deterministic rules engine run inside Starr's environment. An optional vision model is used only for weak pages. The SOAP adapter uses an idempotent outbox, and an officer workbench is where every decision is approved or overridden with a reason.

## Data residency approach

1. **Deploy in India.** The app is one Docker image. Production runs in AWS ap-south-1 (Mumbai) or Azure Central India, or on Starr's own servers via `docker compose`. The database and file storage are in the same region.
2. **Local by default.** OCR (Tesseract), rules, fraud checks and storage run in-region. With `LLM_PROVIDER=none`, no claim data leaves the server.
3. **In-region model when needed.** If Starr approves a model, use an India-hosted endpoint (Vertex AI asia-south1, Bedrock ap-south-1, Azure OpenAI Central India) or a self-hosted open model. Configured through `LLM_BASE_URL` with no code change.
4. **Minimise what is sent.** To read a page, only the page that failed local OCR is sent. For a clause question, only the clause wording and the facts it needs: the diagnosis, the procedure, unknown bill lines, or the amounts of that deduction. The officer chat needs the text of that one claim, so a model is switched on only when it runs in India.
5. **Controls.** Encryption at rest (volume / RDS encryption) and TLS in transit. Officer login, an audit trail with a verifiable hash chain, and retention configured to Starr's policy.

The demo deployment uses synthetic data only.

## Pilot with 5 officers

| Week | What happens | Exit criterion |
|---|---|---|
| 1–2 | Shadow mode: the copilot decides every claim the 5 officers handle; officers decide as usual; we compare | Agreement ≥ 95% on payable amount for 2 weeks of claims |
| 3–4 | Assist mode: officers work from the workbench and approve or override; every override has a reason | Override reasons reviewed weekly; rules or extraction fixed |
| 5–6 | Straight-through for clean claims: `approve` with no flags is pushed to the core after a supervisor spot-check of 10% | No payment errors in spot-checks; supervisor sign-off |
| 7 | Decision on scale-up to the next team | Metrics below met |

### Releasing a rule change during the pilot

The 2027 change is the model for every later one:

1. Add the new version with its start date. Old claims keep the old rules.
2. Run the gold set and the new cases, before and after. Nothing may change for old claims.
3. Release. Queued claims choose their rules by admission date; undecided claims handled under the wrong version are queued again; officer decisions stay.
4. Officers check the first 20 claims under the new rules by hand before relying on them.
5. To go back, redeploy the previous image. The database has no new columns, so the old code still runs.

## Success metrics

| Metric | Today | Pilot target |
|---|---|---|
| Turnaround from receipt to decision | 4 days | Same day for clean claims, under 1 day overall |
| Officer time per claim | (measure in weeks 1–2) | Halved |
| Payable amount accuracy vs officer | n/a | ≥ 98% within ₹1 |
| Override rate | n/a | Under 10%, falling week on week |
| Fraud signals confirmed by investigators | n/a | ≥ 50% precision; no planted case missed |
| Cost per claim (compute + model) | n/a | Under ₹2 |

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| OCR misreads an amount | Bill table checksum against the printed total, guarded repair, low-confidence fields marked "check", vision fallback |
| False fraud alarms annoy officers | Flags need confident reads; OCR-explainable gaps are not flagged; flag precision tracked |
| Core system slow or down | Calls run in background jobs with retries; decisions wait in an idempotent outbox; a claim the core has not confirmed is never approved |
| A check cannot run and nobody notices. This happened on our first deploy day: a wrong core password gave 11 wrong answers | `/healthz` reports the core login, and the claim becomes a query that says what was not checked |
| Rule change hits claims in the queue | Rules version comes from the admission date, never from the processing date |
| Network status missing, 15% overpaid | Claim goes to an officer with both amounts shown; the answer is remembered for that hospital |
| Scope change mid-week | Rules live in `policies.yaml`; co-pay conditions are data; claim type flows through the pipeline; CHANGELOG and evals updated with each change |
| Officers do not trust the numbers | Every field links to its source page; every line shows its rule and clause; no claim is paid without an officer before weeks 5–6, and then only clean claims |
| Model data leaves India | Model off by default; in-region endpoint only; only what the question needs is sent |
