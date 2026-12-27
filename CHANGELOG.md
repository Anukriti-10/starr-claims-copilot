# Changelog

## [1.2.0] — Hindi pages, and no approval while the core is down

**Shipped to the live link:** 27 Dec 2026, 5:30 pm IST — https://starr-claims-demo.duckdns.org

### What went wrong after 1.1.0, and what we changed

After the first deploy `/healthz` was green, but one claim said "core system unavailable". The core password on the server had a typing mistake. Every member lookup failed, the app fell back to the ID card, and the ID card does not say when a policy started. So the waiting-period rules were skipped and **11 of the 60 claims had the wrong answer**. The password was corrected, all 64 claims on the site were processed again, and all 60 public claims then matched our reference run, with 20/20 on the gold set.

A green light that hides this is a design fault, so:

- **No core, no approval.** If the core does not confirm the member, the claim is a `query` with that reason, not an approval.
- **`/healthz` reports the core login** (`"core": "ok"`, `"login refused…"` or `"not answering"`). It is tested at start-up.
- **The claim page says it loudly** and has a "Process again" button.

### Incomplete claims

The same fault in another form: a check that cannot run must not count as passed. Before this version, a claim without a discharge summary could be approved, and a bill photo with the amounts cut off was rejected with ₹0.

- **A missing discharge summary, or a diagnosis, admission date, bill amount, bill total or room rate that cannot be read, makes the claim a `query`.** The reason names the missing part and clauses 7.1 and 7.2.
- **A bill that is cut off above its total** is reported as incomplete, not as `total_mismatch`.
- **A damaged file no longer stops the claim.** The other documents are read, and an officer is told which file is broken.
- **Two events never get the same time.** The Windows clock can stand still for 16 ms. Two claims could get the same arrival time, and then the original bill could be flagged instead of the copy. The live server runs Linux, where this was not seen.

### New

- **Hindi pages (bonus).** Bills, discharge summaries and prescriptions in Hindi are read on our own server, with English or Hindi digits. Unclear pages go to an officer with the doubt written out. Results and limits are in the README.
- **"Explain in plain words" (M3).** The clauses that changed the amount, explained by the model when one is on, or shown as the policy wording when none is. The model can explain the wording, but it never decides the money: code drops any explanation with a wrong quote or a new number.
- **Tighter limits on the model.** It is asked about clauses only for illnesses and bill lines our tables do not know (before, it was asked on every claim). It can no longer replace bill amounts that do not add up, because that could hide a tampered bill. Anything it reads that affects the amount, on a page or in a clause, is confirmed by an officer.
- **A model inside India.** The OpenAI-style client can be pointed at GPT-5.6 on Amazon Bedrock in Mumbai. It has not answered yet: on 27 Dec Amazon refused the test calls for this new account ("Operation not allowed"), so the live link runs with no model. Three small open models were tested as well and not switched on: one explained a clause the wrong way round (see ARCHITECTURE.md). `python -m scripts.probe_llm` tests the settings, `LLM_MAX_CALLS_PER_DAY` limits the cost.

### Not changed

Rules, test hook and database tables. All 60 public claims give the same decision, amount and clauses as 1.1.0.

## [1.1.0] — change request M7 for the 2027 policy year

**Shipped to the live link:** 27 Dec 2026, 2:45 am IST — https://starr-claims-demo.duckdns.org

### What changed

- **Rules by date.** `policies.yaml` now has `rule_versions`. The version is chosen from the claim's admission date: before 1 Jan 2027 the old rules, from that day the new ones.
- **Day-care claims (CR-1).** A claim is day-care when the discharge summary says so, or admission and discharge are on the same date. The room-rent limit (4.1) and proportionate deduction (4.2) are skipped. Non-payables, waiting periods, the cataract sub-limit and co-pay still apply.
- **Non-network co-pay (CR-2).** 15% is added to any age co-pay, 30% at most in total. The percentages are added and applied once, after all other deductions.
- **Unknown network status goes to an officer.** The officer sets it on the claim; we remember it for that hospital and work the claim out again.
- **Test hook:** the result has one new field, `"claim_type": "inpatient" | "daycare"`. Nothing else in the hook changed.
- **Workbench:** claim type in the queue, on the claim and in the decision reasons; a hospital panel to set network status.
- **LLM clause interpretation (M3).** With a model configured, it reads the clause wording for diagnoses and bill lines the tables do not know. An answer counts only if its quote is word for word in the clause. A possible exclusion goes to an officer, never straight to zero.

### Why

Starr Health approved two changes for its new policy year. The wording is in `policies/change_request_2027.md`.

### Effect on claims already in the queue

- Queued claims need nothing: the worker picks the rules by admission date.
- Finished 2026 claims are not recalculated. All 60 public claims were run on the code before and after the rule change: same decision, amount and clauses.
- Finished claims admitted in 2027 that the old code had handled are queued again at start-up (`app/rollout.py`), unless an officer has already decided them.

### Results before and after

| | Before | After |
|---|---|---|
| Our 14 change-request cases correct | 3/14 | 14/14 |
| Total payable error on them | ₹44,584 | ₹0 |
| Gold set: decisions and payable exact | 20/20 | 20/20 |

### Assumptions to confirm with Starr

- A claim admitted before 1 Jan 2027 is reported as `inpatient` even if it was a same-day stay, because the day-care type did not exist under those rules.
- `CR-1` and `CR-2` are our own ids. The three policy PDFs do not contain these rules yet.
- Dates up to `FUTURE_DATE_GRACE_DAYS` ahead are accepted with a note to the officer. The demo uses 120 days so 2027 claims can be tried before they happen; production should use 1.

### Fixed

- **Honest bills flagged as tampered.** A dotted zero read as 9 raised `total_mismatch` on 3 of the 60 public claims (CLM031, CLM033, CLM057). Doubtful digits are now compared with the page's own zeros (`app/ingestion/digits.py`). The two bills whose printed totals really differ (CLM008, CLM041) are still flagged.
- **Different bills flagged as duplicates.** Clean bills on one template look alike. An image match now also needs the same amount and admission date.
- **The original bill flagged instead of only its copy.** A claim is now compared only with claims received before it, so sending CLM004 again no longer flags it because CLM032 copied it. If a copy finishes first, it is checked again once the original is in.
- **Failed claims stayed on "processing".** When retries ran out, the failure handler waited for a lock its own caller held.
- **The audit chain could break** when two workers wrote at the same moment.
- **Reconcile could confirm a decision the core never got.** The core answers `PENDING` for a claim it does not know. A reference number and the same amount are now required.
- **Age at admission** is worked out from the date of birth. The core's `Age` is the age today.
- The mock core now holds the sandbox's real policy start dates, so waiting-period rejections show up in tests.
- `.env` is loaded automatically; a redirect can no longer lead a download to an internal address.

## [1.0.0] — first version

Written on 21 Dec 2026, committed in steps from 23 to 25 Dec.

- Ingestion: PDF and photo rendering with deskew; local OCR with word boxes; page classification; template parsing; row-by-row bill reader with a checksum.
- Adjudication: clauses 3.1, 3.2, 4.1, 4.2, 4.3, 5.1, 5.2, 6.1 and the sum insured (1.3).
- Fraud: `duplicate_bill`, `impossible_dates`, `total_mismatch`, `name_age_mismatch`.
- Core: SOAP adapter with session refresh, retries and an idempotent outbox, matched to the live sandbox on 24 Dec.
- Job queue with retries, hash-chained audit trail, test hook.
