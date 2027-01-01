# Assignment Submission Checklist & 100-Point Rubric Tracker

Mapped directly to Sections 6–7 of [AI_Engineer_Assignment_Lead_Automation_Candidate.md](../problem-statement/AI_Engineer_Assignment_Lead_Automation_Candidate.md).

## 100-Point Rubric Scorecard

| Criteria | Max | Current | Status | Remaining Action |
| :--- | ---: | ---: | :---: | :--- |
| **1. Workflow & agent design** | 15 | **15** | `[x]` | Complete — 4-stage Kafka pipeline, deterministic routing, real Jev→LLM cascade wired into workers, `eval_harness.py`, and `langsmith_eval.py`. |
| **2. Qualification & scoring quality** | 20 | **18** | `[~]` | CoT-ordered strict JSON Schemas, 1-page [docs/scoring-rubric.md](./scoring-rubric.md), 4-band confidence calibration, `expected_fields` on 30-lead dataset. Finalize with full 30/30 live paid-model run. |
| **3. Evaluation rigor** | 20 | **13** | `[~]` | Offline harness & 50 tests pass, but live OpenRouter run stopped at 13/30 (`402`). Top up credits and save full 30/30 V1 vs. V2 report (`--output docs/eval-live-30.json`) + update [prompts/EVAL_REPORT.md](../prompts/EVAL_REPORT.md). |
| **4. CRM, routing & reliability** | 15 | **15** | `[x]` | Complete — 10-table v0 schema, account-scoped `user_contacts` + simulated IG profile API, 3-layer idempotency, per-stage DLQs, full `LLMUsageLog` + LangSmith stage telemetry. |
| **5. Guardrails & compliance** | 10 | **10** | `[x]` | Complete — blacklist/opt-out first, `scrubadub` + `detect-secrets`, Jev context profanity/injection gate, 60-case guardrail dataset, template-only outbound, masked `structlog`. |
| **6. Product thinking** | 10 | **10** | `[x]` | Complete — [docs/mini-prd.md](./mini-prd.md) + operational Apple-HIG Dashboard (Work Queue, Events, Overview, Monitoring + Last-10 Speed-to-Lead, Demo). |
| **7. Code, docs & demo** | 10 | **8** | `[ ]` | [docs/reflection.md](./reflection.md), README disclosure, and 4 `EMAILJS_*` keys in `.env` are done. Remaining: (1) record 3–5 min demo video; (2) `git init` + push public GitHub repo. |
| **Core Total** | **100** | **89** | | **+5–8 Bonus** ready (Dashboard + Monitoring tab, Hinglish/INR handling, LangSmith tracing + `langsmith_eval.py`). |

---

## Remaining User Actions to Submit

1. **Switch model in [.env](../.env) for live evals/demo:**
   - Set `LLM_REASONING_MODEL=google/gemini-3.8-flash` and `LLM_DECISION_MODEL=typesafe/jev-latest` (with OpenRouter credits).
   - *(Optional)* Install LangSmith (`.venv/bin/pip install -e ".[observability]"`) and set `LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY`.
2. **Run one full live 30/30 V1 vs. V2 benchmark (also populates the Monitoring tab):**
   ```bash
   .venv/bin/python -m backend.scripts.eval_harness \
     --dataset datasets/e2e/eval_leads_30.jsonl \
     --provider openrouter \
     --output docs/eval-live-30.json \
     --compare-classifiers intent-compact-v1,intent-cot-v2
   ```
   Then copy the confusion matrix, per-class precision/recall, field accuracy, latency/cost, and V1 vs. V2 summary into [prompts/EVAL_REPORT.md](../prompts/EVAL_REPORT.md).
3. **Live Demo Video (3–5 min) & Public GitHub Repo:**
   - Reset local Postgres (`docker compose down -v && docker compose up -d && .venv/bin/alembic upgrade head && .venv/bin/python -m backend.scripts.seed_demo`), start API + 4 workers, and record Hot / Warm / Cold / Adversarial end-to-end.
   - `git init`, verify `.env` and `.agents/` are ignored, commit cleanly, and push to a public GitHub repo.
