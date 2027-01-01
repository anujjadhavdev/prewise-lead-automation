# Engineering Reflection

## What Worked Well
- **Jev Decisions + Reasoning LLM Cascade:** Pairing a calibrated single-choice decision model (`typesafe/jev-latest` at ~550–780 ms and \$0.000014/call) for guardrails, intent fast-pathing, and 90-day semantic dedup with a strict-schema reasoning model (`google/gemini-3.8-flash`) cut token spend on noise/greetings/opt-outs to zero while preserving full field extraction for real leads.
- **Deterministic Python Ownership:** Keeping state transitions, confidence gating (`< 0.60`), rate limits, opt-out re-checks, and outbound template assembly in pure Python made the pipeline auditable, testable (50 fast unit/regression tests), and immune to LLM routing hallucinations.
- **Prompt Versioning & Auto-Generated Wire Docs:** Storing prompts as `.md` templates + `.json` manifests and generating `prompts/CONSTRUCTED_PROMPTS.md` caught subtle issues early (such as leaking downstream `< 0.60` thresholds into prompts or passing internal `lead_id` noise into dedup).

## Current Limitations & Trade-Offs
- **At-Least-Once Email Delivery:** `message_sender` calls EmailJS before committing `OutboundStatus.SENT`. A crash or network timeout after EmailJS accepts the request could trigger a duplicate email on retry; an outbox/idempotency-key pattern or provider-side deduplication would close that window.
- **Single-Turn Warm Follow-Up:** Warm leads receive up to two clarifying questions via template, but there is no stateful multi-turn conversation memory beyond 90-day active-lead dedup.
- **Simulated Instagram Boundary:** Instagram profile enrichment (`/mock/instagram/profiles/{account_id}/{sender_id}`) and outbound DMs are simulated rather than wired to Meta's Graph API.
- **Live Benchmark Budget:** Provider credit exhaustion cut the initial Gemini 3.8 Flash run short at 13/30 cases (100% accuracy on completed cases); completing the full 30/30 live V1 vs. V2 matrix requires topping up OpenRouter credits.

## What I Would Build Next (v1)
1. **Stateful Multi-Turn Qualification:** Merge prospect replies into an existing `WARM` lead thread and re-score incrementally until it promotes to `HOT` or times out.
2. **Idempotent Delivery Outbox:** Persist a `SENDING` lock state and provider message ID before/after EmailJS calls so retries never double-send.
3. **Live Meta Graph + CRM Sync:** Swap `SimulatedInstagramProfileResolver` and simulated DM delivery for Meta Webhooks/Graph API and push `HOT` leads directly into HubSpot/Linear with Slack alerts.
4. **Continuous Eval & Calibration:** Run nightly LangSmith experiments against production anonymized edge cases to track confidence drift and prompt regressions automatically.
