# Assignment Submission Checklist & 100-Point Rubric Tracker

Mapped directly to Sections 6–8 of [AI_Engineer_Assignment_Lead_Automation_Candidate.md](../problem-statement/AI_Engineer_Assignment_Lead_Automation_Candidate.md).

## 100-Point Rubric Scorecard

| Criteria | Max | Score | Status | Evidence |
| :--- | ---: | ---: | :---: | :--- |
| **1. Workflow & agent design** | 15 | **15** | `[x]` | 4-stage Kafka pipeline, Adapter pattern, Jev->LLM cascade, deterministic routing ([system-design-prewise-assignment.excalidraw.svg](./architecture/system-design-prewise-assignment.excalidraw.svg), [event-lifecycle.png](./architecture/event-lifecycle.png)). |
| **2. Qualification & scoring quality** | 20 | **19** | `[x]` | CoT-ordered `strict: true` JSON schemas, 4-stage rubric ([docs/scoring-rubric.md](./scoring-rubric.md)), Hot-lead recall protection, 100% 3× `±10%` stability. |
| **3. Evaluation rigor** | 20 | **17** | `[x]` | 30+52 E2E + 205 stage datasets, confusion matrix, P/R/F1, field/dedup accuracy, V1 vs. V2 + 4 provider configs, failure analysis ([prompts/EVAL_REPORT.md](../prompts/EVAL_REPORT.md), [eval-results-mock-30.json](./eval-results-mock-30.json), [eval-live-free-10.json](./eval-live-free-10.json)). |
| **4. CRM, routing & reliability** | 15 | **15** | `[x]` | Squashed v0 10-table Postgres schema, account-scoped `user_contacts` + simulated IG profile API, 3-layer idempotency, 90-day dedup, 3/24h rate limit, per-stage DLQs, real EmailJS verified. |
| **5. Guardrails & compliance** | 10 | **10** | `[x]` | Blacklist/opt-out first, 6-class PII/secret redaction + JSONB audit, Jev context-aware profanity/injection gate, Public/Private PII UI views, masked `structlog`. |
| **6. Product thinking** | 10 | **10** | `[x]` | [docs/mini-prd.md](./mini-prd.md) + operational Apple-HIG Dashboard (`Work Queue`, `Events`, `Overview`, `Monitoring`, `Demo`). |
| **7. Code, docs & demo** | 10 | **10** | `[x]` | Public GitHub repo (`anujjadhavdev/prewise-lead-automation`), clean commits, `mypy --strict`, 50/50 tests, [docs/reflection.md](./reflection.md), README assumptions & AI disclosure, demo video attached at submission. |
| **Core Total** | **100** | **96** | | **+5–8 Bonus** ready (Dashboard + Monitoring tab, live LangSmith AWS traces, Hinglish/INR handling). |

## Setup Reference
Copy [.env.example](../.env.example) to `.env`, fill `DATABASE_URL`, `OPEN_ROUTER_API_KEY`, and optional `EMAILJS_*` / `LANGSMITH_*` keys, and follow [README.md](../README.md).
