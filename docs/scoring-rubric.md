# Lead Scoring Rubric (v2)

## 1. Purpose
Standardize how Prewise Digital qualifies inbound B2B AI/software agency inquiries into `HOT`, `WARM`, or `COLD` so high-intent buyers reach a human rep immediately while exploratory leads get concise follow-up questions and low-fit noise is parked without wasting rep time.

## 2. Qualification Signals & Weights
The scoring model (`prompts/scoring/lead-rubric-cot-v2.md`) extracts six structured fields before scoring: `need`, `budget`, `timeline`, `decision_maker`, `company_or_location`, and `contact_info`. Each signal contributes to the composite qualification picture:

| Signal | Weight | High-Intent Example | Low / Missing Example |
| :--- | :---: | :--- | :--- |
| **Project Need / Scope** | **30%** | Concrete deliverable (*"AI support chatbot integrated with Zendesk"*, *"MVP web app"*) | Vague (*"curious about AI"*) or non-service (*"looking for internship"*) |
| **Budget Readiness** | **25%** | Explicit commercial budget (*"$25k"*, *"₹12L"*, *"approved Q2 budget"*) | *"Free"*, *"student project"*, *"₹500"*, or unstated |
| **Timeline / Urgency** | **20%** | Near-term launch (*"this month"*, *"next 2 weeks"*, *"Q2 deadline"*) | *"Maybe next year"*, *"just browsing"*, unstated |
| **Decision Authority** | **15%** | Founder, CTO, VP, Head of Ops, Engineering Manager, Procurement | Student, intern, anonymous commenter with no org context |
| **Company / Context** | **10%** | Named B2B company, team size, or live product/stack context | No business context |

## 3. Tier Definitions & Deterministic Actions

| Tier | Criteria | Confidence Gate | Automated Action |
| :--- | :--- | :---: | :--- |
| **HOT** | Clear commercial service need **AND** urgent timeline **AND** (stated budget **OR** decision-maker authority). | `confidence ≥ 0.60` | `SEND_MEETING_LINK`: Assign active sales rep, send calendar booking link, CC rep. |
| **WARM** | Plausible commercial service need (real business or product interest), **but** missing 2+ key qualification details (typically budget and/or timeline). | `confidence ≥ 0.60` | `SEND_FOLLOW_UP`: Send 1–2 targeted `clarifying_questions` tailored to the missing fields. |
| **COLD** | Non-commercial or severely misaligned inquiry (student homework, personal hobby, zero-budget/free request, spammy vendor pitch, or unactionable noise that slipped past classification). | `confidence ≥ 0.60` | `PARK_LEAD`: Close lead (`CLOSED`) with no outbound message. |
| **Low Confidence (Any Tier)** | Model confidence `< 0.60` due to ambiguity, conflicting signals, or incomplete context. | `confidence < 0.60` | `ESCALATE_HUMAN`: Hand over to an active rep (`HANDED_OVER`, `owner_type=HUMAN`) rather than guessing. |

## 4. B2B Agency Rationale
- **Protect Hot-Lead Recall:** In a high-ticket B2B agency (\$10k–\$100k+ engagements), missing one Hot lead is far costlier than asking a Warm lead two clarifying questions. The prompt and rubric therefore bias borderline commercial inquiries toward `WARM` (or low-confidence human escalation) rather than `COLD`.
- **CoT-Ordered Structured Output:** The strict JSON schema forces `extracted_fields → signals → reason → confidence → score` so the model grounds its tier in concrete extracted evidence before emitting the final label.
- **Deterministic Routing Separation:** The LLM outputs `score` and `confidence` only; Python (`src/backend/workers/routing.py`) owns all state transitions, employee assignment, and outbound template selection.
