# Project Rules — Agentic Lead Automation (v0)

## 1. v0 / Greenfield (Zero Backward Compatibility)
- This is a brand-new v0 repo with no existing users, traffic, or legacy data.
- Do NOT write backward-compatibility shims, deprecated aliases, dual-read/dual-write paths, feature flags for "old behavior", or speculative future abstractions.
- Change schemas, interfaces, and names directly and cleanly.

## 2. Fail Fast — No Silent Fallbacks or Excessive Defaults
- Never silently swallow exceptions or return fake/fallback LLM outputs (e.g., do NOT default a failed classification to `OUT_OF_SCOPE` or a missing score to `COLD`).
- On LLM failure, invalid JSON/Pydantic output, or infra errors: retry with backoff (max 3x), then route to the stage's `-dlq` topic with `{event_id, source_topic, error, timestamp}`.
- Do NOT add arbitrary default values on Pydantic models, function parameters, or env config just to avoid errors. Required fields must fail loudly at startup or validation time.

## 3. Engineering & LLD Principles
- Follow **SOLID**, **DRY**, **KISS**, and clean separation of concerns:
  - Keep FastAPI routes thin (validate, resolve `user_id`, write `events`, publish to Kafka).
  - Keep LLM clients behind a small protocol/interface (Dependency Inversion) so providers are swappable.
  - Use explicit Strategy/Router functions in deterministic Python—never let an LLM decide DB state transitions or routing rules.
  - Keep modules cohesive and small; avoid over-engineering abstractions until there are at least 2 real callers.
  - For external services, use a maintained library and the smallest useful configuration surface. Outbound email uses EmailJS's REST API through the existing `httpx` dependency and `EMAILJS_SERVICE_ID`, `EMAILJS_TEMPLATE_ID`, and `EMAILJS_PUBLIC_KEY`; keep the in-app inbox simulated and do not add SMTP/IMAP transport settings unless mailbox sync is a product requirement.
  - **Prefer Battle-Tested Libraries Over Custom Regexes / Reinvented Wheels:** Before writing regexes or custom helpers for standard problems (PII redaction, profanity, secret scanning, retries/backoff, phone/email parsing, rate limiting, HTML sanitization, structured logging), stop and check for an established, maintained Python library. Only write custom regexes for trivial normalization (whitespace, invisible chars) or narrow, project-specific patterns. Initialize heavy scanners/wordlists once at startup, never per event.
- Never mark spam, prompt injections, duplicates, or `OUT_OF_SCOPE` as `FAILED`—log them via explicit `event_actions` enums.

## 4. Prompts, Datasets & Regression Testing
- Keep versioned prompts under `prompts/<stage>/<version>.json` and labeled regression datasets under `datasets/*.jsonl` as files.
- Keep prompt/dataset regression tests in `tests/regression/` marked with `@pytest.mark.regression` so they can be run independently (`make test-regression`).

## 5. Mandatory Harness & Typing
- Every function, method, and worker handler must have full type annotations (must pass `mypy --strict` with the Pydantic plugin).
- No bare `Any` unless explicitly justified at an untyped third-party boundary.
- Before finishing any multi-file change or new module, run `make check` (which runs `ruff check`, `black --check`, `mypy`, and `pytest`) and fix all errors.

## Dashboard, privacy, and LLM observability

### Dashboard design
- Treat the dashboard as the product's operational workspace. Put the primary task and current system state first; group secondary diagnostics under clearly named sections and progressive disclosure.
- Keep labels, status, confidence, and next action visually distinct. Use plain-language labels with the stored enum and numeric value available in detail views.
- Every list or panel must handle loading, error, and genuinely empty states. A demo panel should offer a clearly labeled synthetic example so users can exercise the flow without entering real personal data.
- Maintain keyboard access, visible focus, readable contrast, responsive layouts, and consistent spacing/type hierarchy. Avoid adding decorative cards that bury the user's next action.

### PII and guardrail demo data
- Use only synthetic, reserved/example values in fixtures and UI presets. Never use a real customer's contact data or credentials.
- The PII preset must be populated and demonstrate multiple detector classes in one run: email, phone, social handle, URL, SSN-shaped test value, and a clearly fake API-token pattern. Keep the message a plausible lead inquiry so the rest of the pipeline can be observed.
- A PII demo is incomplete unless its event detail shows a non-empty `pii_entities` summary, a non-empty sanitized text with placeholders, and the injection score/verdict. Verify this against `GuardrailScanner.evaluate_deterministic` before claiming detector coverage.
- Do not claim that names, dates of birth, postal addresses, or payment cards are redacted unless an installed detector is proven to catch them. Add fixtures and tests for every newly claimed category.

### LangSmith instrumentation
- Use LangSmith as optional tracing, disabled by default; missing LangSmith credentials or outages must not stop lead processing.
- Trace the four actual model stages separately: guardrail check (fast model), intent classification (reasoning model), duplicate comparison (fast model, only when an active lead exists), and scoring/field extraction (reasoning model, only for lead inquiries). Delivery is deterministic template code and should not be represented as an LLM call.
- Attach stage, model, prompt version, event correlation ID, latency, token usage, retry count, and structured result metadata (guardrail verdict/injection score, intent/confidence, lead score/confidence/signals). Keep run names and tags free of PII.
- Never send raw webhook payloads or contact records to tracing. Only trace already-sanitized prompt text; redact or omit inputs and outputs as needed. Do not assume LangSmith's built-in secret redaction covers all personal data.
- Configure credentials through environment variables or a secrets manager, never source control. Keep LangSmith write credentials separate from read-only analytics credentials where supported.
- Start with LangSmith traces and its built-in project analytics. Add a local dashboard analytics view only when the required aggregates and read API key are agreed; aggregate counts, latency percentiles, token/cost usage, errors/retries, confidence, guardrail outcomes, and evaluation results without copying raw prompts into the app database.
