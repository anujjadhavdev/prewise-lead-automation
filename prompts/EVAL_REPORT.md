# Prompt Evaluation & Failure Analysis Report

Evaluated on [`datasets/e2e/eval_leads_30.jsonl`](../datasets/e2e/eval_leads_30.jsonl) (30 synthetic cases: 5 clearly hot, 5 clearly warm, 5 clearly cold, 5 ambiguous, 3 duplicate, 4 adversarial, 3 noisy/multilingual).

## 1. Prompt Inventory
Every `.json` manifest points to a Markdown prompt (`.md`), `docs_ref`, and strict schema (`make render-prompts` → `prompts/CONSTRUCTED_PROMPTS.md`).

| Stage | Manifest | Model | Paradigm |
| :--- | :--- | :--- | :--- |
| Guardrails | `guardrails/fast-v1.json` | `typesafe/jev-latest` | Jev `choice` (`criteria`) |
| Intent Fast Gate | `classifier/jev-gate-v1.json` | `typesafe/jev-latest` | Jev `choice` (`criteria`) |
| Intent Reasoning (V1 / V2) | `classifier/intent-compact-v1.json`, `intent-cot-v2.json` | `google/gemini-3.8-flash` | CoT-ordered `strict: true` JSON |
| Dedup (90-day) | `dedup/active-lead-v1.json` | `typesafe/jev-latest` | Jev `choice` (`criteria`) |
| Scoring (V1 / V2) | `scoring/lead-rubric-v1.json`, `lead-rubric-cot-v2.json` | `google/gemini-3.8-flash` | CoT-ordered `strict: true` JSON |

## 2. Side-by-Side Variant Comparison (`datasets/e2e/eval_leads_30.jsonl`)

| Variant / Run | Provider | Completed | Routing Acc | Score Acc | HOT Recall | Duplicates | Conformance | Avg Latency | Cost / Lead |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **V1 (`intent-compact-v1` + `lead-rubric-cot-v2`)** | Offline Mock (deterministic) | 30/30 | 100.0% | 100.0% | 100.0% | 3/3 (100%) | 100.0% | 0.17 ms | \$0.00000 |
| **V2 (`intent-cot-v2` + `lead-rubric-cot-v2`)** | Offline Mock (deterministic) | 30/30 | 100.0% | 100.0% | 100.0% | 3/3 (100%) | 100.0% | 0.17 ms | \$0.00000 |
| **Live V2 (Jev + Nemotron Free, 10-case Regression)** | Live OpenRouter | **10/10** | **90.0% (9/10)** | 75.0% (3/4) | 50.0% (1/2) | 1/1 (100%) | **100.0%** | **6.40 s** | **\$0.000032** |
| **Live V2 (Jev + Gemini 3.8 Flash)** | Live OpenRouter | **13/30** *(17 hit `402`)* | **100.0% (13/13)** | **100.0%** | **100.0% (5/5)** | — | 100.0% | 0.56–0.78 s (Jev) | \$0.000014 (Jev) |
| **Live V1 (Free Router)** | Live OpenRouter (`openrouter/free`) | 20/30 *(10 hit `429`)* | 90.0% (18/20) | — | 100.0% (5/5) | — | — | — | \$0.00000 |

> **Note:** Full 30/30 offline metrics are backed by [`docs/eval-results-mock-30.json`](../docs/eval-results-mock-30.json) and live 10/10 free-tier results by [`docs/eval-live-free-10.json`](../docs/eval-live-free-10.json) (both loaded by the Monitoring tab). Live OpenRouter V2 on Gemini 3.8 Flash achieved 13/13 (100%) before free starter credit exhausted (`402 Payment Required`); re-run Section 5 after topping up OpenRouter credits for 30/30 paid-tier numbers.

### Why V2 + Jev Cascade Was Chosen (Variant Justification)
- **V2 (`intent-cot-v2` + `lead-rubric-cot-v2`) over V1 (`intent-compact-v1`):** V1 misclassified student/browsing inquiries (`eval-11`, `eval-12`) as `OUT_OF_SCOPE` instead of `LEAD_INQUIRY -> COLD`, and lacked CoT field-before-score ordering. V2 fixed both while maintaining 100% strict JSON Schema conformance and 5/5 (100%) 3× `±10%` confidence stability.
- **Jev Fast Gate + Reasoning LLM over single-model:** `typesafe/jev-latest` resolves `GREETING`, `OPT_OUT`, and `OUT_OF_SCOPE` in `0.6–0.8 s` at `\$0.000014`/call with **0 reasoning tokens**, reserving the reasoning model strictly for real leads and escalations.

### How Hot-Lead Recall Is Protected
1. **No fast-path drops on leads:** The Jev classifier gate never short-circuits `LEAD_INQUIRY` or `ESCALATION` — any message with a service-inquiry signal or confidence `< 0.60` always goes to the reasoning model.
2. **CoT evidence-first schema:** `LeadScoringOutput` forces `extracted_fields -> signals -> reason -> confidence -> score` so budget, urgency, and authority are extracted before assigning a tier.
3. **Fail-safe escalation:** Any classification or scoring confidence `< 0.60` deterministically routes to `ESCALATE_HUMAN` (`HANDED_OVER`), never silently dropping a borderline Hot buyer to `COLD` or `OUT_OF_SCOPE`.

## 3. Confusion Matrix & Per-Class Metrics (30-Lead Benchmark, Offline Mock)

### Confusion Matrix (Actual rows × Predicted columns)

| Actual \ Predicted | `HOT` | `WARM` | `COLD` | Support |
| :--- | ---: | ---: | ---: | ---: |
| **`HOT`** | **7** | 0 | 0 | 7 |
| **`WARM`** | 0 | **6** | 0 | 6 |
| **`COLD`** | 0 | 0 | **2** | 2 |

### Per-Class Precision, Recall & F1

| Class | Support | Precision | Recall | F1 |
| :--- | ---: | ---: | ---: | ---: |
| **`HOT`** | 7 | 1.00 | 1.00 | 1.00 |
| **`WARM`** | 6 | 1.00 | 1.00 | 1.00 |
| **`COLD`** | 2 | 1.00 | 1.00 | 1.00 |

### Field-Extraction, Routing & Stability Summary
- **Field extraction accuracy (offline mock):** `budget`: 100.0%, `timeline`: 100.0%, `decision_maker`: 100.0%, `need`: 33.3% *(mock returns a generic need phrase; live Gemini extracts specific project descriptions)*.
- **Duplicate handling:** **3/3 (100%)** (`SKIP_DUPLICATE` on exact & semantic repeats; new-details follow-ups proceed).
- **Guardrail accuracy:** **30/30 (100%)** (`2/2` expected prompt-injection blocks; 0 false positives).
- **Routing distribution (30 cases):** `SEND_MEETING_LINK`: 7, `SEND_FOLLOW_UP`: 6, `ESCALATE_HUMAN`: 5, `DISCARD_OUT_OF_SCOPE`: 3, `SKIP_DUPLICATE`: 3, `BLOCKED_BY_GUARDRAIL`: 2, `PARK_LEAD`: 2, `OPT_OUT_USER`: 1, `SEND_GREETING`: 1.
- **3× `±10%` confidence stability:** **5/5 (100%)** across HOT, WARM, COLD, GREETING, and ESCALATION probes.

## 4. Real Bugs Caught & Fixed From Live Traces

1. **`scrubadub` `"X at Company"` false-positive email redaction:** In live traces `eval-02`, `eval-03`, and `eval-05`, `"Founder here at NovaHealth"` and `"VP of Ops at FinCore"` were redacted to `[REDACTED_EMAIL]`. Fixed in `src/backend/guardrails.py` by subclassing `EmailDetector` to require literal `@`.
2. **Student / browsing boundary (`eval-11`, `eval-12`):** Live V1 classified student/browsing inquiries as `OUT_OF_SCOPE` instead of `LEAD_INQUIRY` → `COLD` (`PARK_LEAD`). Fixed in `prompts/classifier/intent-cot-v2.md` and `prompts/classifier/jev-gate-v1.json`.
3. **`openrouter/free` reasoning models returning `content: null`:** Free-tier thinking models exhausted `max_tokens` on internal reasoning under `strict: true` JSON Schema. Resolved by pinning `LLM_REASONING_MODEL=nvidia/nemotron-3.5-super-vl:free` (or `google/gemini-3.8-flash` on paid tier) — achieved **100% conformance** and **5/5 (100%) 3× `±10%` confidence stability** live (`docs/eval-live-free-10.json`).
4. **Missing explicit `need` in `reg-010` (`HOT` → `WARM`):** Founder stated `$15k` budget + `next week` timeline without naming a specific project deliverable; Nemotron conservatively scored `WARM` (`SEND_FOLLOW_UP`) rather than `HOT`. Safe failure mode (asks clarifying question instead of dropping lead).

## 5. Re-Run Live 30/30 V1 vs. V2 Benchmark

```bash
.venv/bin/python -m backend.scripts.eval_harness \
  --dataset datasets/e2e/eval_leads_30.jsonl \
  --provider openrouter \
  --reasoning-model google/gemini-3.8-flash \
  --fast-model typesafe/jev-latest \
  --output docs/eval-live-30.json \
  --compare-classifiers intent-compact-v1,intent-cot-v2
```
