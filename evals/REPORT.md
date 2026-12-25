# Evals: gold set (20 claims)

Core: `mock`, LLM: `none`. Reproduce with `python -m evals.run_evals`.

- Decision accuracy: **100%**
- Payable exact: **20/20**, mean absolute error ₹0.0
- Clause citations exact: **20/20**
- Field micro-F1: **1.0**
- Model cost per claim: ₹0.0

| Field | Precision | Recall | F1 |
|---|---|---|---|
| patient_name | 1.0 | 1.0 | 1.0 |
| admission_date | 1.0 | 1.0 | 1.0 |
| discharge_date | 1.0 | 1.0 | 1.0 |
| diagnosis | 1.0 | 1.0 | 1.0 |
| total_billed | 1.0 | 1.0 | 1.0 |

| Step | p50 (s) | p95 (s) |
|---|---|---|
| download_s | 0.0 | 0.01 |
| extract_s | 28.23 | 40.47 |
| reconcile_s | 0.0 | 0.0 |
| core_s | 0.02 | 0.04 |
| fraud_s | 0.0 | 0.01 |
| adjudicate_s | 0.0 | 0.0 |
| total_s | 28.34 | 40.59 |

| Claim | Decision (gold) | Payable (gold) | Flags |
|---|---|---|---|
| CLM001 | approve (approve) | 51300 (51300) |  |
| CLM002 | partial (partial) | 29900 (29900) |  |
| CLM003 | partial (partial) | 83767 (83767) |  |
| CLM004 | approve (approve) | 35700 (35700) |  |
| CLM005 | partial (partial) | 33733 (33733) |  |
| CLM006 | approve (approve) | 84400 (84400) |  |
| CLM007 | approve (approve) | 83900 (83900) |  |
| CLM008 | query (query) | 43743 (43743) | total_mismatch |
| CLM009 | partial (partial) | 100080 (100080) |  |
| CLM010 | partial (partial) | 44145 (44145) |  |
| CLM011 | approve (approve) | 114500 (114500) |  |
| CLM012 | partial (partial) | 40000 (40000) |  |
| CLM013 | partial (partial) | 24000 (24000) |  |
| CLM014 | partial (partial) | 56080 (56080) |  |
| CLM015 | partial (partial) | 59845 (59845) |  |
| CLM016 | query (query) | 40000 (40000) | impossible_dates |
| CLM017 | approve (approve) | 131400 (131400) |  |
| CLM018 | partial (partial) | 24000 (24000) |  |
| CLM019 | partial (partial) | 33522 (33522) |  |
| CLM020 | partial (partial) | 35000 (35000) |  |

## Change request M7: day-care claims and the non-network co-pay

Cases in `evals/cr_cases.json`. CR cases test the rules; CRD cases are PDFs read by the whole pipeline.
"Before" is the same facts under the 2026 rules. "After" chooses the rules by admission date.

| | Before | After |
|---|---|---|
| Correct decision, amount and claim type | 3/14 | **14/14** |
| Total payable error | ₹44,584 | **₹0** |
| Gold set, payable exact | 20/20 | 20/20 (all admitted in 2026, same rules) |

| Case | What it checks | Before | After | Expected | Type |
|---|---|---|---|---|---|
| CR01 | Client's own example: Senior 20% + non-network 15%, capped at 30% | partial ₹40,000 | partial ₹35,000 | partial ₹35,000 | inpatient |
| CR02 | Smart age co-pay 10% + non-network 15% = 25% | partial ₹45,000 | partial ₹37,500 | partial ₹37,500 | inpatient |
| CR03 | Smart under 61: non-network 15% only | approve ₹50,000 | partial ₹42,500 | partial ₹42,500 | inpatient |
| CR04 | Same-date stay is day-care: a dear room no longer cuts the claim | partial ₹19,333 | approve ₹29,000 | approve ₹29,000 | day-care |
| CR05 | Both rules: Senior day-care cataract, non-network. Sub-limit 30,000, then 30% | partial ₹24,000 | partial ₹21,000 | partial ₹21,000 | day-care |
| CR06 | CR01 admitted one day before the cut-off keeps the old rules | partial ₹40,000 | partial ₹40,000 | partial ₹40,000 | inpatient |
| CR07 | CR04 admitted one day before the cut-off keeps the old rules | partial ₹19,333 | partial ₹19,333 | partial ₹19,333 | inpatient |
| CR08 | Network not known: an officer decides, the claim is not guessed | approve ₹50,000 | query ₹50,000 | query ₹50,000 | inpatient |
| CR09 | The summary says day-care although the dates differ; 5.1 still applies | approve ₹30,000 | approve ₹30,000 | approve ₹30,000 | day-care |
| CR10 | Waiting period still rejects a day-care cataract | reject ₹0 | reject ₹0 | reject ₹0 | day-care |
| CRD1 | Day-care cataract at a non-network hospital, Senior: sub-limit then 30% | partial ₹24,000 | partial ₹21,000 | partial ₹21,000 | day-care |
| CRD2 | Same-date dialysis in a room above the Family limit: nothing is cut | partial ₹23,333 | approve ₹27,000 | approve ₹27,000 | day-care |
| CRD3 | Inpatient, non-network, Smart aged 63: 10% + 15% | partial ₹31,500 | partial ₹26,250 | partial ₹26,250 | inpatient |
| CRD4 | Day-care paper, but admitted in 2026: old rules, room cut, no 15% | partial ₹23,333 | partial ₹23,333 | partial ₹23,333 | inpatient |
