# Agentic Lead Automation (Prewise)

Event-driven lead capture, qualification, scoring, and routing pipeline built with **FastAPI**, **Kafka (Redpanda)**, **PostgreSQL (Supabase-compatible)**, **OpenRouter (Jev Decisions + Gemini 3.8 Flash)**, **EmailJS**, and an **Alpine.js** operational dashboard.

## Architecture

### System Design
![System Architecture](./docs/architecture/system-design-prewise-assignment.excalidraw.svg)

### Event Lifecycle
![Event Lifecycle](./docs/architecture/event-lifecycle.png)

1. **Ingestion (`FastAPI`):** `POST /webhooks/instagram` & `POST /webhooks/web` validate payloads, resolve/create users via account-scoped `user_contacts` (+ simulated `GET /mock/instagram/profiles/{account_id}/{sender_id}`), enforce DB idempotency, and publish to `raw-events`.
2. **Guardrails (`guardrails_worker`):** Short-circuits blacklisted/opted-out users first; strips invisible Unicode, masks PII/secrets (`scrubadub`, `detect-secrets`), checks regex injections, then runs **Jev Decisions** (`typesafe/jev-latest`) for context-aware injection & abuse detection (`sanitized-events`).
3. **Classification (`classifier_worker`):** **Jev-first cascade** short-circuits high-confidence `GREETING`, `OPT_OUT`, and `OUT_OF_SCOPE`; routes `LEAD_INQUIRY`, `ESCALATION`, and low-confidence cases to **Gemini 3.8 Flash** with a deterministic `< 0.60` human-escalation gate (`lead-inquiries`).
4. **Lead Processing (`lead_processor`):** 2-layer 90-day dedup (exact match → Jev `DUPLICATE_NO_NEW_INFO >= 0.80`), then CoT-ordered Pydantic scoring (`extracted_fields → signals → reason → confidence → score`) and deterministic routing (`HOT` → meeting booking + human handover; `WARM` → follow-up + up to 2 clarifying questions; `COLD` → park; `< 0.60` → human review).
5. **Delivery (`message_sender`):** Re-checks opt-out and 3/day rate limit, then sends template-constrained emails via one-way **EmailJS REST API** (`httpx.AsyncClient`). Exhausted 3x `tenacity` retries route to per-stage `-dlq` topics.

## Quickstart

```bash
cp .env.example .env           # Fill DATABASE_URL, OPEN_ROUTER_API_KEY, and EMAILJS_* keys
docker compose up -d           # Start PostgreSQL + Redpanda (Kafka)
.venv/bin/alembic upgrade head # Apply single clean v0 10-table schema
.venv/bin/python -m backend.scripts.seed_demo
```

Start the API + workers (dashboard at `http://localhost:8000/`):
```bash
.venv/bin/uvicorn backend.api.main:app --reload
.venv/bin/python -m backend.workers.guardrails_worker
.venv/bin/python -m backend.workers.classifier_worker
.venv/bin/python -m backend.workers.lead_processor
.venv/bin/python -m backend.workers.message_sender
```

## Evaluation & Quality Checks

```bash
make check            # ruff, black --check, mypy --strict, pytest (unit + regression)
make test-unit        # core application code tests only
make test-regression  # prompt & stage-dataset regression tests
make render-prompts   # regenerate prompts/CONSTRUCTED_PROMPTS.md

# Run 30-lead E2E benchmark (live OpenRouter Jev + Gemini)
.venv/bin/python -m backend.scripts.eval_harness \
  --dataset datasets/e2e/eval_leads_30.jsonl --provider openrouter \
  --compare-classifiers intent-compact-v1,intent-cot-v2
```

## Key Files & Deliverables
- **Product, Rubric & Reflection:** [docs/mini-prd.md](./docs/mini-prd.md) · [docs/scoring-rubric.md](./docs/scoring-rubric.md) · [docs/reflection.md](./docs/reflection.md)
- **Prompts & Wire Schemas:** [prompts/README.md](./prompts/README.md) · [prompts/CONSTRUCTED_PROMPTS.md](./prompts/CONSTRUCTED_PROMPTS.md) · [prompts/EVAL_REPORT.md](./prompts/EVAL_REPORT.md)
- **Datasets (205 stage + 112 E2E cases):** [datasets/README.md](./datasets/README.md)
- **Submission Checklist:** [docs/submission-checklist.md](./docs/submission-checklist.md)

## Assumptions (Input Scope)
- **Instagram DMs:** Each DM is treated as a complete, self-contained message (no multi-turn DM conversation history is analyzed) and text-only (no image, video, or audio attachments).
- **Instagram Comments:** Post content and captions are ignored; comment replies are treated as self-contained text-only messages (no media attachments).
- **Multi-Account Identity:** `source_account_id` is stored alongside `sender_id` assuming Prewise may operate multiple Instagram business accounts, with an upstream profile service simulated at `GET /mock/instagram/profiles/{account_id}/{sender_id}`.
- **Simulated External Boundaries:** Instagram webhook ingestion and outbound DMs are simulated; website outbound emails send live via one-way EmailJS REST API (optional skip in Demo UI when no target email is supplied).

## Design Decisions
- **Two-Model Cascade (Fast Gate + Reasoning LLM):** `typesafe/jev-latest` handles Guardrails, Classifier fast-path (`GREETING`, `OPT_OUT`, `OUT_OF_SCOPE` at 0 LLM tokens), and 90-day semantic dedup; the reasoning LLM runs only on `LEAD_INQUIRY`, `ESCALATION`, or `< 0.60` confidence with CoT-ordered `strict: true` JSON schemas.
- **Confidence Gate (`< 0.60` -> Human):** Any classification or score below `0.60` deterministically escalates to a human rep (`ESCALATE_HUMAN`) to protect B2B Hot-lead recall—reviewing an uncertain inquiry is far cheaper than dropping a high-ticket buyer.
- **Warm Follow-Ups (Max 2 Questions, Single-Turn):** Warm leads receive at most 2 targeted clarifying questions (`warm_follow_up_v1`) to minimize buyer friction; replies arrive as new events and pass through 90-day deduplication.
- **90-Day Deduplication (`p ≥ 0.80`) & Rate Limit (`3 / 24h`):** Exact matches skip at 0 model calls; semantic duplicates require `≥ 0.80` confidence so follow-ups with new budget/timeline details are never dropped. Per-user 3-messages/24h cap prevents outbound spam.
- **Deterministic Python Routing & DLQs:** Models never mutate DB state or pick routes directly. Failed jobs retry 3× with exponential backoff before routing to per-stage `-dlq` topics.

## AI-Tool Disclosure
AI coding assistants (Antigravity / ChatGPT) were used for implementation, prompt iteration, and test scaffolding. All architecture decisions, schemas, guardrails, and evaluation criteria were designed, reviewed, and verified against the codebase.
