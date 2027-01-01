# Classification, Filtering & Lead Scoring Rubric (v2)

End-to-end decision criteria across all four pipeline stages: safety filtering, intent classification, 90-day deduplication, and Hot/Warm/Cold lead scoring.

---

## Stage 1 · Guardrails & Safety Filter (`prompts/guardrails/fast-v1.json`)

Deterministic checks run first (zero model cost), followed by a calibrated single-choice Jev Decisions gate (`typesafe/jev-latest`).

| Priority | Verdict / Reason | Trigger Criteria | Automated Action |
| :---: | :--- | :--- | :--- |
| 1 | `FAIL` (`BLACKLISTED`) | `users.is_blacklisted == true` | `BLOCKED_BY_GUARDRAIL` (`events.status = IGNORED`) |
| 2 | `FAIL` (`OPTED_OUT`) | `users.is_opted_out == true` | `BLOCKED_BY_GUARDRAIL` (`events.status = IGNORED`) |
| 3 | *Sanitize (always)* | Normalize invisible Unicode; redact 6 classes (`EMAIL`, `PHONE`, `TWITTER`, `URL`, `SOCIAL_SECURITY_NUMBER`, `SECRET`) via `scrubadub` + `detect-secrets` + token-prefix regex | Replaces raw PII with `[REDACTED_*]`; stores counts only in `event_guardrails.pii_entities` |
| 4 | `FAIL` (`PROMPT_INJECTION`) | Spoofed delimiter tags, regex override patterns, or Jev detects instruction override / jailbreak / score hijacking | `BLOCKED_BY_GUARDRAIL` (`events.status = IGNORED`) |
| 5 | `FAIL` (`PROFANITY`) | Jev detects directed abusive harassment or slurs (**casual emphatic profanity** like *"fucking awesome app"* passes) | `BLOCKED_BY_GUARDRAIL` (`events.status = IGNORED`) |
| 6 | `PASS` (`NONE`) | Safe inbound message | Forward sanitized text to `sanitized-events` |

---

## Stage 2 · Intent Classification Cascade (`prompts/classifier/jev-gate-v1.json` → `intent-cot-v2.json`)

Two-tier cascade: Jev fast gate short-circuits high-confidence (`≥ 0.60`) non-lead traffic at 0 reasoning tokens; `LEAD_INQUIRY`, `ESCALATION`, and ambiguous (`< 0.60`) messages escalate to the reasoning LLM (`strict: true` CoT schema: `reason → confidence → intent`).

| Intent Enum | Definition & Examples | Fast-Path Eligible? | Confidence Gate | Automated Action |
| :--- | :--- | :---: | :---: | :--- |
| **`LEAD_INQUIRY`** | Any request, brief, pricing/timeline question, or exploration of Prewise AI/software services (including students/hobbyists asking about building something). | Never (always reasoning LLM) | `≥ 0.60` | Forward to `lead-inquiries` (Stage 3 & 4) |
| **`ESCALATION`** | Angry complaints, billing/refund disputes, legal threats, or explicit request to speak with a human/manager. | Never (always reasoning LLM) | Any | `ESCALATE_HUMAN` (assign active rep) |
| **`OPT_OUT`** | Unsubscribe / stop messaging / do-not-contact requests. | Yes (`≥ 0.60`) | `≥ 0.60` | `OPT_OUT_USER` (`users.is_opted_out = true`) |
| **`GREETING`** | Pure greeting (*"Hi"*, *"Hello"*) with zero project or business details. | Yes (`≥ 0.60`) | `≥ 0.60` | `SEND_GREETING` (approved welcome template) |
| **`OUT_OF_SCOPE`** | Unrelated chatter, job/internship applications, vendor pitches, or spam with zero service-buying intent. | Yes (`≥ 0.60`) | `≥ 0.60` | `DISCARD_OUT_OF_SCOPE` (no reply) |
| *Low Confidence* | Any classification with `confidence < 0.60` (e.g., `"Price?"`, cryptic one-liners, conflicting cues). | — | `< 0.60` | `ESCALATE_HUMAN` (deterministic override) |

---

## Stage 3 · 90-Day Active-Lead Deduplication (`prompts/dedup/active-lead-v1.json`)

Runs only for `LEAD_INQUIRY` when the same user has an open (`status != CLOSED`) lead created within `DEDUP_WINDOW_DAYS` (90 days). Only sanitized lead texts are compared (zero internal IDs/status leaked).

| Layer | Verdict | Criteria | Automated Action |
| :---: | :--- | :--- | :--- |
| 1 (Deterministic) | `EXACT_MATCH` | Normalized whitespace/case matches an existing active lead (0 model calls) | `SKIP_DUPLICATE` |
| 2 (Jev Decisions) | `DUPLICATE_NO_NEW_INFO` (`p ≥ 0.80`) | Pure follow-up / reminder repeating the same active inquiry with no new qualification info | `SKIP_DUPLICATE` |
| 2 (Jev Decisions) | `NEW_DETAILS_OR_PROJECT` (or `p < 0.80`) | Adds new budget, timeline, scope, or asks about a distinct project | Proceed to Stage 4 (Lead Scoring) |

---

## Stage 4 · Lead Qualification & Scoring Rubric (`prompts/scoring/lead-rubric-cot-v2.json`)

The reasoning LLM enforces a CoT-ordered strict JSON schema (`extracted_fields → signals → reason → confidence → score`) so every tier is grounded in concrete extracted evidence.

### Qualification Signals & Weights

| Signal | Weight | Strong Buying Signal | Weak / Missing Signal |
| :--- | :---: | :--- | :--- |
| **Project Need / Scope** | **30%** | Concrete deliverable (*"AI support chatbot for Zendesk"*, *"CRM triage workflow"*) | Vague (*"curious about AI"*) or non-commercial |
| **Budget Readiness** | **25%** | Explicit commercial budget (*"$25k"*, *"₹12L"*, *"approved Q2 budget"*) | *"Free"*, *"student project"*, *"₹500"*, or unstated |
| **Timeline / Urgency** | **20%** | Near-term launch (*"this week"*, *"within 2 weeks"*, *"this month"*) | *"Next year"*, *"just exploring"*, or unstated |
| **Decision Authority** | **15%** | Founder, CEO, CTO, VP, Head of Ops, Engineering Manager, Procurement | Student, intern, anonymous commenter with no org context |
| **Company / Context** | **10%** | Named B2B company, team size, or live product/stack context | No business context |

### Tier Definitions & Deterministic Routing (`src/backend/workers/routing.py`)

| Tier | Criteria | Confidence Gate | Lead Status | Automated Action |
| :--- | :--- | :---: | :--- | :--- |
| **`HOT`** | Clear commercial service need **AND** urgent timeline **AND** (stated budget **OR** decision-maker authority). | `≥ 0.60` | `HANDED_OVER` (`HUMAN`) | `SEND_MEETING_LINK`: Assign active rep, send booking reply + CC rep. |
| **`WARM`** | Plausible commercial service need, **but** missing 2+ key details (typically budget and/or timeline). | `≥ 0.60` | `FOLLOW_UP_SENT` (`AI_AGENT`) | `SEND_FOLLOW_UP`: Send 1–2 targeted `clarifying_questions` for the missing fields. |
| **`COLD`** | Non-commercial or severely misaligned inquiry (student homework, personal hobby, zero-budget/free request, unactionable noise). | `≥ 0.60` | `CLOSED` (`AI_AGENT`) | `PARK_LEAD`: Close lead with zero outbound spam. |
| *Low Confidence* | Any score with `confidence < 0.60` due to ambiguity or conflicting signals. | `< 0.60` | `HANDED_OVER` (`HUMAN`) | `ESCALATE_HUMAN`: Hand over to an active rep rather than guessing. |

### B2B Agency Rationale
- **Protect Hot-Lead Recall:** In a high-ticket B2B agency (\$10k–\$100k+ engagements), missing one Hot buyer is far costlier than sending two clarifying questions to a Warm lead. Borderline commercial inquiries therefore default to `WARM` or low-confidence human handover rather than `COLD`.
- **Strict Separation of Concerns:** Models output structured classifications, extracted fields, and confidence only; deterministic Python owns all DB state transitions, rate limits (3 sent messages / 24h / user), opt-out re-checks, and approved outbound templates.
