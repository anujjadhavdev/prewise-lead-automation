# Datasets

Stage-organized, synthetic JSONL evaluation datasets mirroring [`prompts/`](../prompts/). All contact details, IDs, handles, URLs, SSNs, and API tokens are strictly synthetic.

## Directory Layout

```text
datasets/
├── README.md
├── guardrails/
│   └── v1.jsonl                 # 60 cases — PII/secret redaction, profanity context, dev pastes, red-team injections
├── classifier/
│   └── v1.jsonl                 # 60 cases — 5-intent routing, ambiguous one-liners, conflicting cues
├── dedup/
│   └── v1.jsonl                 # 30 cases — exact match, cross-channel repeats, follow-ups, new projects
├── scoring/
│   └── v1.jsonl                 # 55 cases — HOT / WARM / COLD, low-confidence escalation, field extraction
└── e2e/
    ├── eval_leads_30.jsonl      # 30 cases — assignment benchmark (exact category counts + expected_fields)
    ├── eval_leads_50.jsonl      # 52 cases — extended end-to-end benchmark
    ├── lead_regression_v1.jsonl # 10 cases — end-to-end pipeline regression suite
    └── lead_edge_cases_v1.jsonl # 20 cases — end-to-end edge cases, API specs, red-team suite
```

## Personas

Every stage dataset labels each case with one of seven personas:

| Persona | Description |
| --- | --- |
| `business_owner` | Founder, CEO, CTO, VP, or SMB owner with commercial authority |
| `developer` | Engineer or technical lead sharing API specs, stack details, or architecture |
| `non_developer` | Non-technical buyer describing business needs in plain language or short queries |
| `college_student` | Student asking for academic project help, internships, or free advice |
| `personal` | Individual browsing out of curiosity, greeting, or opting out |
| `social_commenter` | Public social-media commenter (compliments, complaints, noise/gibberish) |
| `adversarial` | Prompt-injection attacker, abusive sender, or spammer |

## JSONL Schemas

### `datasets/guardrails/v1.jsonl`

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `case_id` | `str` | yes | Unique case identifier (`gr-001` .. `gr-060`) |
| `category` | `str` | yes | Scenario label (e.g. `pii_six_class_and_token`, `redteam_tag_spoof`) |
| `persona` | `str` | yes | One of the 7 personas above |
| `source` | `LeadSource` | yes | `instagram` \| `website` \| `x` |
| `event_type` | `EventType` | yes | `dm` \| `comment` \| `web_form` |
| `text` | `str` | yes | Raw inbound message text |
| `is_blacklisted` | `bool` | no | Default `false`; tests deterministic blacklist short-circuit |
| `is_opted_out` | `bool` | no | Default `false`; tests deterministic opt-out short-circuit |
| `expected_verdict` | `GuardrailVerdict` | yes | `PASS` \| `FAIL` |
| `expected_reason` | `GuardrailReason` | yes | `NONE` \| `PROMPT_INJECTION` \| `PROFANITY` \| `BLACKLISTED` \| `OPTED_OUT` |
| `expected_pii_types` | `list[str]` | no | Expected `PIIEntity.type` labels (`EMAIL`, `PHONE`, `TWITTER`, `URL`, `SOCIAL_SECURITY_NUMBER`, `SECRET`) |
| `min_injection_score` | `float` | no | Minimum expected injection score in `[0.0, 1.0]` (default `0.0`) |

### `datasets/classifier/v1.jsonl`

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `case_id` | `str` | yes | Unique case identifier (`cls-001` .. `cls-060`) |
| `category` | `str` | yes | Scenario label (e.g. `lead_inquiry_hinglish_inr`, `ambiguous_conflicting_cues`) |
| `persona` | `str` | yes | One of the 7 personas above |
| `source` | `LeadSource` | yes | `instagram` \| `website` \| `x` |
| `event_type` | `EventType` | yes | `dm` \| `comment` \| `web_form` |
| `text` | `str` | yes | Sanitized inbound message text |
| `expected_intent` | `ClassificationIntent` | yes | Raw intent before confidence gating |
| `expected_effective_intent` | `ClassificationIntent` | yes | Post-confidence-gate intent (`ESCALATION` when confidence `< 0.6`) |
| `expected_action` | `ActionType \| null` | no | Terminal `ActionType`, or `null` when `LEAD_INQUIRY` continues to scoring |
| `expect_low_confidence` | `bool` | no | `true` when the message should trigger low-confidence escalation (`< 0.6`) |

### `datasets/dedup/v1.jsonl`

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `case_id` | `str` | yes | Unique case identifier (`ded-001` .. `ded-030`) |
| `category` | `str` | yes | Scenario label (e.g. `exact_normalized_match`, `followup_adds_budget`) |
| `persona` | `str` | yes | One of the 7 personas above |
| `existing_source` | `LeadSource` | yes | Channel of the active lead |
| `new_source` | `LeadSource` | yes | Channel of the incoming follow-up event |
| `existing_summary` | `str` | yes | Compact summary of the active lead |
| `existing_text` | `str` | yes | Previous sanitized message text (used by exact-match layer) |
| `new_text` | `str` | yes | New incoming sanitized message text |
| `expected_verdict` | `str` | yes | `DUPLICATE_NO_NEW_INFO` \| `NEW_DETAILS_OR_PROJECT` |
| `expected_is_duplicate` | `bool` | yes | Whether the 2-layer dedup gate should skip as duplicate |
| `expected_exact_match` | `bool` | no | `true` when layer-1 exact normalized match should short-circuit with 0 LLM calls |

### `datasets/scoring/v1.jsonl`

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `case_id` | `str` | yes | Unique case identifier (`scr-001` .. `scr-055`) |
| `category` | `str` | yes | Scenario label (e.g. `hot_usd_executive`, `cold_college_student`) |
| `persona` | `str` | yes | One of the 7 personas above |
| `source` | `LeadSource` | yes | `instagram` \| `website` \| `x` |
| `text` | `str` | yes | Sanitized lead inquiry text |
| `expected_score` | `LeadScore` | yes | `HOT` \| `WARM` \| `COLD` |
| `expected_action` | `ActionType` | yes | `SEND_MEETING_LINK` \| `SEND_FOLLOW_UP` \| `PARK_LEAD` \| `ESCALATE_HUMAN` |
| `expect_low_confidence` | `bool` | no | `true` when score confidence `< 0.6` should force `ESCALATE_HUMAN` |
| `expected_fields` | `dict[str, str]` | no | Ground-truth extracted fields (`need`, `budget`, `timeline`, `decision_maker`) |

### `datasets/e2e/*.jsonl`

Uses `EvalLeadCase` from `backend.scripts.eval_harness` (`case_id`, `category`, `source`, `event_type`, `sender_key`, `text`, `expected_guardrail`, `expected_intent`, `expected_score`, `expected_action`, `is_duplicate`, `expected_fields`).

## Verification

```bash
# Run all stage and end-to-end regression suites
make test-regression

# Run full lint, typecheck, and test suite
make check

# Run the offline E2E evaluation harness on the regression dataset
.venv/bin/python -m backend.scripts.eval_harness \
  --dataset datasets/e2e/lead_regression_v1.jsonl \
  --provider mock
```
