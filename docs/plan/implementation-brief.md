# Implementation Brief — Agentic Lead Automation

## Tech Stack (Design Principles)
* **FastAPI:** Async-first, native Pydantic validation for webhook payloads and strict LLM structured outputs, plus auto-generated OpenAPI docs.
* **PostgreSQL (Supabase):** Strong ACID guarantees for idempotency keys, enum/FK integrity across the 10-table schema, and zero-ops managed hosting with easy table inspection.
* **Kafka:** Single cluster with state-based topics (`raw-events`, `sanitized-events`, `lead-inquiries`, `outbound-messages` + per-stage `-dlq` topics) for decoupled workers, clean replay, and easy consumer scaling.
* **Python + Pydantic:** Enforces strict schemas at every LLM boundary (classification, dedup comparison, scoring) so routing stays 100% deterministic code.

## Non-Obvious Rules (Not Visible in Diagrams)
* **Exact LLM provider & model:** Use `<provider/model>` with `model_name` and `prompt_version` saved on every `event_classifications` row. (Keep the client behind a thin wrapper so it's swappable.)
* **Outbound Email:** One-way EmailJS REST API through `httpx` (with optional Demo UI skip when no email is entered); Instagram DM delivery is simulated.
* **Status vs. `event_actions`:** Never mark spam, prompt injections, duplicates, or `OUT_OF_SCOPE` as `FAILED`. Reserve `FAILED` strictly for infra/API/retry exhaustion.
* **Idempotency & Concurrency:**
  * Enforce uniqueness on `events.idempotency_key` at the DB level (handle duplicate webhook gracefully with `200 OK`).
  * Skip LLM calls if an event already has a row in `event_classifications`.
  * Re-check `users.is_opted_out` and per-user rate limit inside `Message Sender` right before sending.
* **Kafka Consumer Behavior:** Commit offsets only *after* DB writes succeed. On retry exhaustion (max 3x with backoff), publish to the stage's `-dlq` topic with `{event_id, source_topic, error, timestamp}` and commit so the partition never stalls.
* **Out-of-Scope for v0:** No multi-turn DM history, no image/attachment parsing, and no live Meta Graph API integration beyond the simulated profile resolver.

## Exact Build Order (Work Step-by-Step)
1. **Repo & Config:** Project structure, `.env.example`, Pydantic settings, DB session setup, and `docker-compose.yml` for local Kafka.
2. **DB Schema:** Single squashed v0 migration matching all 10 tables, enums, indexes, and constraints.
3. **Ingestion API (`FastAPI`):** `POST /webhooks/instagram` and `POST /webhooks/web` → validate, resolve/create `user_id` via `user_contacts`, insert `events`, publish `event_id` to `raw-events`.
4. **Workers (one module each):**
   * `guardrails_worker` (`raw-events` → `sanitized-events` / `raw-events-dlq`)
   * `classifier_worker` (`sanitized-events` → `lead-inquiries` / `sanitized-events-dlq`)
   * `lead_processor` (`lead-inquiries` → `outbound-messages` / `lead-inquiries-dlq`)
   * `message_sender` (`outbound-messages` → simulated send / `outbound-messages-dlq`)
5. **Eval Harness:** Script to run the 30-lead dataset through the pipeline and report classification accuracy, routing correctness, and DLQ/guardrail counts.
