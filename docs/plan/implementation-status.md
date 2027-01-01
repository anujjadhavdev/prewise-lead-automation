# Implementation Status

Current implementation state against [`AI_Engineer_Assignment_Lead_Automation_Candidate.md`](../../problem-statement/AI_Engineer_Assignment_Lead_Automation_Candidate.md).

Legend: `[x]` implemented, `[~]` partial / awaiting live provider credentials, `[ ]` pending user action.

## Functional Pipeline
- [x] Normalized Instagram and Website webhook ingestion with optional HMAC verification, DB-first account-scoped `user_contacts` lookup, simulated Instagram Profile API (`GET /mock/instagram/profiles/{account_id}/{sender_id}`), and replay recovery for failed/unqueued events.
- [x] Website schema requires `company`, `role`, and `requirement`; `extract_raw_text` forwards all three downstream.
- [x] Guardrails worker: blacklist/opt-out short-circuit first → Unicode normalization + `scrubadub` PII redaction + `detect-secrets` masking + injection regex → **Jev Decisions** (`typesafe/jev-latest`) gate for context-aware profanity & injection.
- [x] Classifier worker: **Jev-first cascade** (`>= 0.60` short-circuits `OUT_OF_SCOPE`/`OPT_OUT`/`GREETING`) → **Gemini 3.8 Flash** (`strict: true` CoT schema) for `LEAD_INQUIRY`, `ESCALATION`, and `< 0.60` ambiguity → deterministic `< 0.60` human escalation.
- [x] Lead processor: 2-layer 90-day active-lead dedup (exact match → Jev `DUPLICATE_NO_NEW_INFO >= 0.80` on sanitized lead texts only) → CoT scoring (`extracted_fields → signals → reason → confidence → score`) → deterministic routing (`HOT`/`WARM`/`COLD`/`< 0.60`).
- [x] Outbound delivery: re-checks `is_opted_out` and 3/day rate limit; one-way **EmailJS REST API** (`httpx.AsyncClient`, skipped in Demo UI when no target email is entered); simulated Instagram DMs; 3× retries + stage-specific Kafka DLQs.

## Observability, Evals & Deliverables
- [x] 10-table squashed v0 SQL migration (`migrations/sql/0001_init_lead_automation_schema.sql`) mirrored in SQLAlchemy models & indexes, including `llm_usage_logs`.
- [x] Apple-HIG Operational Dashboard (`Work Queue`, `Events`, `Overview`, `Monitoring`, `Demo`) + optional fail-open LangSmith tracing (`tracing.py`, `langsmith_eval.py`).
- [x] Versioned prompts (`prompts/`), auto-generated wire payloads (`prompts/CONSTRUCTED_PROMPTS.md`), 205 stage + 112 E2E dataset cases (`datasets/`), Mini PRD (`docs/mini-prd.md`), Scoring Rubric (`docs/scoring-rubric.md`), and Reflection (`docs/reflection.md`).
- [~] Live 30/30 OpenRouter V1 vs. V2 benchmark (`docs/eval-live-30.json` + `prompts/EVAL_REPORT.md`) pending OpenRouter credit top-up.
- [ ] 3–5 min demo video and `git init` + public GitHub push.
