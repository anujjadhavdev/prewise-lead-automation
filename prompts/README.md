# Prompt Architecture & Design Standards

This directory separates **System One decision prompts (Jev)** from **System Two generative prompts (Reasoning LLMs)** because they use fundamentally different APIs and prompting techniques.

## 1. Two Prompting Paradigms

| Paradigm | Endpoint & Model | Prompting Technique | Used In |
| :--- | :--- | :--- | :--- |
| **Jev Decisions API** | `POST /api/v1/decisions` (`typesafe/jev-latest`) | **No persona fluff, no CoT, no JSON formatting instructions.** Literal `instructions` referencing backticked `state` field paths (e.g. `` `message` ``, `` `existing_active_leads` ``) + mutually-exclusive `criteria` dictionary passing the *Careful Person* test. Code branches on calibrated `probabilities`. | `guardrails/fast-v1`, `classifier/jev-gate-v1`, `dedup/active-lead-v1` |
| **Reasoning LLM (Structured Output)** | `POST /api/v1/chat/completions` (`google/gemini-3.8-flash`) | Clear analyst persona, explicit security/factuality boundary, **CoT-first Pydantic JSON Schema** (`extracted_fields → signals → reason → confidence → label`), and calibrated few-shot examples across personas & Hinglish/INR. | `classifier/intent-compact-v1` (baseline), `classifier/intent-cot-v2` (active), `scoring/lead-rubric-v1` (baseline), `scoring/lead-rubric-cot-v2` (active) |

## 2. Variant Matrix (When to Use Each)

| Stage | Manifest | Role | When Used |
| :--- | :--- | :--- | :--- |
| **Guardrails** | `guardrails/fast-v1.json` | Jev security gate | Runs after deterministic blacklist/opt-out/PII/secret/regex checks pass. Blocks prompt injection & directed abuse; passes casual emphasis & developer specs. |
| **Classifier (Fast Gate)** | `classifier/jev-gate-v1.json` | Jev fast-path filter | Runs first on every sanitized event. Short-circuits high-confidence (`>= 0.6`) `GREETING`, `OPT_OUT`, and `OUT_OF_SCOPE` with 0 reasoning-LLM calls. |
| **Classifier (V1 / V2)** | `classifier/intent-compact-v1.json`, `classifier/intent-cot-v2.json` | Reasoning LLM classifier | Runs on `LEAD_INQUIRY`, `ESCALATION`, or low-confidence (`< 0.6`) Jev outputs. `intent-cot-v2` is active; `intent-compact-v1` is the A/B baseline. |
| **Deduplication** | `dedup/active-lead-v1.json` | Jev 90-day semantic dedup | Runs after zero-cost exact-match check when active leads exist within 90 days. Skips only on `DUPLICATE_NO_NEW_INFO` with `confidence >= 0.80`. |
| **Scoring (V1 / V2)** | `scoring/lead-rubric-v1.json`, `scoring/lead-rubric-cot-v2.json` | Reasoning LLM qualifier & scorer | Extracts structured CRM fields + up to 2 clarifying questions and scores `HOT` / `WARM` / `COLD`. `lead-rubric-cot-v2` (few-shot + Hot-recall protected) is active; `lead-rubric-v1` is the A/B baseline. |

## 3. Shared Canonical Definitions (Reused Across Stages)
- **Confidence Gate (`0.60`):** Any classification or lead score below `0.60` deterministically escalates to `ESCALATE_HUMAN` in Python (`src/backend/workers/routing.py`).
- **Hot-Recall Protection:** Commercial buyers with urgent/near-term timelines + budget (USD or INR/lakhs) or decision-maker authority are always `HOT`, regardless of Hinglish, typos, or casual profanity.
- **Template-Constrained Delivery:** Models never write free-form outbound emails; `src/backend/workers/outbound.py` maps structured outputs to approved static templates.

See [EVAL_REPORT.md](./EVAL_REPORT.md) for benchmark results and failure analysis.
