# Confirmed v1 Assumptions and Runtime

## Event and user identity

- Instagram events in scope: DMs and comments on Prewise Instagram posts. A comment's provider event ID is its comment ID; keep the parent media ID as event context. A DM uses its message ID. Keep the Instagram account ID and sender ID as separate fields.
- Resolve Instagram identity through an upstream profile service using `(instagram_account_id, sender_id)`. The service is assumed to return a name and email. Its provider and endpoint remain unconfirmed. Meta's documented comment webhook provides sender ID and username; it does not provide commenter email.
- Website form requires name, work email, company, role, and requirement. Phone is optional. Do not ask for location.
- Normalize email to lowercase and phone to E.164. Reuse and update an existing user when a supplied structured contact matches; create a user with a new UUID when no contact matches.
- Assume no v1 case where supplied contacts match different users. Free-text email/phone found in an Instagram comment or DM is stored with the event/lead only; it does not update `users` or `user_contacts`.
- A repeated provider event ID is idempotent and does not reprocess. A different event from the same user is saved and processed as a new event.
- If profile lookup is asynchronous, persist the event first and keep it unqueued until identity resolves. Lookup failure must retain the event for retry or review.
- Outbound email uses EmailJS's REST API through `httpx`, connected to the user's Gmail service (and can be skipped per run in the Demo UI when no target email is supplied). Instagram DM delivery is simulated.

## LLMs, prompts, and evaluation

- OpenRouter is the model gateway (`typesafe/jev-latest` for Decisions; `google/gemini-3.8-flash` for reasoning). Existing OpenRouter credentials are reused; Jev needs no separate key.
- Deterministic `< 0.60` confidence gates escalate ambiguous classifications and scorings to a human rep.
- Deterministic PII/secret masking and deterministic guardrails run before remote model calls. Do not send raw webhook text to tracing.
- Keep stage prompts versioned. Compare prompt/model variants against the same labelled dataset. Use offline mock regressions for routine changes and a separate, opt-in live-model evaluation for provider behavior.
- Optional fail-open LangSmith tracing is wired (`tracing.py`, `langsmith_eval.py`) and disabled by default (`LANGSMITH_TRACING=false`). It captures stage, model, prompt version, latency, token usage, retries, and structured decisions using only sanitized text.

## Current runtime

- `docker-compose.yml` starts local PostgreSQL and Redpanda. Redpanda exposes Kafka-compatible topics.
- FastAPI serves the static dashboard and publishes event IDs to `raw-events`. Workers consume pipeline topics and publish the next stage; exhausted failures go to per-stage DLQs.
- Current local `DATABASE_URL` points to PostgreSQL on localhost. The running demo uses the local PostgreSQL container, not a hosted Supabase project. The schema is PostgreSQL/Supabase-compatible.
- FastAPI and worker processes currently run from the host virtual environment. Docker does not yet contain the API or workers.
- Production deployment still needs the identity-service endpoint, production secrets, public HTTPS webhook host, Meta app permissions/tokens, and a deployment target for API and workers.
