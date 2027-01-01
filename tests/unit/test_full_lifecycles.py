"""End-to-end lifecycle and CoT schema verification across all pipeline paths."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import Settings
from backend.db.enums import (
    ActionType,
    ClassificationIntent,
    GuardrailReason,
    GuardrailVerdict,
    LeadScore,
    LeadStatus,
    OutboundChannel,
    assert_valid_lead_transition,
)
from backend.email_delivery import EMAILJS_SEND_URL, OutboundSender
from backend.guardrails import build_guardrail_scanner
from backend.kafka.topics import RAW_EVENTS_TOPIC, dlq_topic_for
from backend.llm.decisions import MockDecisionClient
from backend.llm.mock import DeterministicMockLLMClient
from backend.llm.protocol import (
    ClassificationOutput,
    LeadScoringOutput,
)
from backend.llm.tasks import classify_message, score_message
from backend.prompts import load_prompt
from backend.workers.lead_processor import evaluate_duplicate_with_jev
from backend.workers.outbound import build_greeting_body, build_scoring_body
from backend.workers.routing import (
    decide_classification,
    resolve_intent_action,
    resolve_score_action,
)
from backend.workers.runner import HandlerResult, process_with_retry_and_dlq

REPO_ROOT = Path(__file__).resolve().parents[2]
GUARDRAILS_PROMPT = load_prompt(REPO_ROOT / "prompts/guardrails/fast-v1.json")
CLASSIFIER_PROMPT = load_prompt(REPO_ROOT / "prompts/classifier/intent-cot-v2.json")
SCORING_PROMPT = load_prompt(REPO_ROOT / "prompts/scoring/lead-rubric-cot-v2.json")
DEDUP_PROMPT = load_prompt(REPO_ROOT / "prompts/dedup/active-lead-v1.json")


def _settings() -> Settings:
    return Settings(
        DATABASE_URL="postgresql+asyncpg://user:pass@localhost/db",
        KAFKA_BOOTSTRAP_SERVERS="localhost:9092",
        OPEN_ROUTER_API_KEY=SecretStr("test-key"),
        LLM_REASONING_MODEL="google/gemini-3.8-flash",
        VERIFY_WEBHOOK_SIGNATURES=False,
        MAX_RETRIES=3,
        RATE_LIMIT_MAX_MESSAGES_PER_DAY=3,
        DEDUP_WINDOW_DAYS=90,
        EMAILJS_SERVICE_ID="service_test",
        EMAILJS_TEMPLATE_ID="template_test",
        EMAILJS_PUBLIC_KEY="public_test",
        EMAILJS_PRIVATE_KEY=SecretStr("private_test"),
    )


def test_cot_json_schema_puts_reasoning_and_signals_before_final_decision() -> None:
    cls_props = list(ClassificationOutput.model_json_schema()["properties"].keys())
    assert cls_props.index("reason") < cls_props.index("intent")

    score_props = list(LeadScoringOutput.model_json_schema()["properties"].keys())
    assert score_props.index("extracted_fields") < score_props.index("signals")
    assert score_props.index("signals") < score_props.index("reason")
    assert score_props.index("reason") < score_props.index("score")


async def test_hot_lead_lifecycle_with_pii_redaction_and_emailjs_delivery() -> None:
    scanner = build_guardrail_scanner()
    llm = DeterministicMockLLMClient()
    raw_msg = (
        "Hi, I am VP Operations at Acme Ops. We have a $25k budget to launch an AI "
        "chatbot this month. Email alex.demo@example.com or +1 202-555-0147."
    )

    gr = await scanner.evaluate_with_jev(
        raw_msg,
        is_blacklisted=False,
        is_opted_out=False,
        decision_client=MockDecisionClient(),
        decision_model=GUARDRAILS_PROMPT.model_name,
        guardrails_prompt=GUARDRAILS_PROMPT,
    )
    assert gr.verdict is GuardrailVerdict.PASS
    assert "[REDACTED_EMAIL]" in gr.sanitised_text
    assert "[REDACTED_PHONE]" in gr.sanitised_text

    cls = await classify_message(
        llm,
        model=CLASSIFIER_PROMPT.model_name,
        prompt=CLASSIFIER_PROMPT,
        source="website",
        event_type="web_form",
        sanitised_text=gr.sanitised_text,
    )
    decision = decide_classification(
        original_intent=cls.parsed.intent,
        confidence=cls.parsed.confidence,
        reason=cls.parsed.reason,
        threshold=CLASSIFIER_PROMPT.confidence_threshold,
    )
    assert decision.effective_intent is ClassificationIntent.LEAD_INQUIRY
    assert resolve_intent_action(decision.effective_intent) is None

    scored = await score_message(
        llm,
        model=SCORING_PROMPT.model_name,
        prompt=SCORING_PROMPT,
        source="website",
        sanitised_text=gr.sanitised_text,
    )
    assert scored.parsed.score is LeadScore.HOT
    assert_valid_lead_transition(LeadStatus.NEW, LeadStatus.SCORED)
    assert_valid_lead_transition(LeadStatus.SCORED, LeadStatus.HANDED_OVER)
    action = resolve_score_action(
        score=scored.parsed.score,
        confidence=scored.parsed.confidence,
        threshold=SCORING_PROMPT.confidence_threshold,
    )
    assert action is ActionType.SEND_MEETING_LINK

    template_id, body = build_scoring_body(scored.parsed)
    assert template_id == "hot_meeting_link_v1"

    response = Mock(spec=httpx.Response)
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = response
    sender = OutboundSender(_settings(), client=client)
    await sender.send(
        channel=OutboundChannel.EMAIL,
        recipient="alex.demo@example.com",
        cc_email="aarav@prewise.example.com",
        template_id=template_id,
        body=body,
        event_id="evt-hot-1",
    )
    client.post.assert_awaited_once()
    assert client.post.call_args.args[0] == EMAILJS_SEND_URL


async def test_warm_cold_greeting_optout_escalation_dedup_lifecycles() -> None:
    scanner = build_guardrail_scanner()
    llm = DeterministicMockLLMClient()

    # 1. Warm lead -> FOLLOW_UP_SENT with clarifying questions
    warm = await score_message(
        llm,
        model=SCORING_PROMPT.model_name,
        prompt=SCORING_PROMPT,
        source="instagram",
        sanitised_text="We are exploring AI automation for our support team, not sure on budget yet.",
    )
    assert warm.parsed.score is LeadScore.WARM
    assert_valid_lead_transition(LeadStatus.SCORED, LeadStatus.FOLLOW_UP_SENT)
    template_id, body = build_scoring_body(warm.parsed)
    assert template_id == "warm_follow_up_v1"
    assert "Prewise" in body

    # 2. Cold lead -> PARK_LEAD -> CLOSED
    cold = await score_message(
        llm,
        model=SCORING_PROMPT.model_name,
        prompt=SCORING_PROMPT,
        source="instagram",
        sanitised_text="Just browsing for a college student project, zero budget.",
    )
    assert cold.parsed.score is LeadScore.COLD
    assert (
        resolve_score_action(
            score=cold.parsed.score,
            confidence=cold.parsed.confidence,
            threshold=0.6,
        )
        is ActionType.PARK_LEAD
    )
    assert_valid_lead_transition(LeadStatus.SCORED, LeadStatus.CLOSED)

    # 3. Greeting -> approved template
    greet = await classify_message(
        llm,
        model=CLASSIFIER_PROMPT.model_name,
        prompt=CLASSIFIER_PROMPT,
        source="instagram",
        event_type="dm",
        sanitised_text="Hello",
    )
    assert resolve_intent_action(greet.parsed.intent) is ActionType.SEND_GREETING
    g_tpl, g_body = build_greeting_body()
    assert g_tpl == "greeting_v1"
    assert "Prewise" in g_body

    # 4. Sensitive escalation -> ESCALATE_HUMAN
    esc = await classify_message(
        llm,
        model=CLASSIFIER_PROMPT.model_name,
        prompt=CLASSIFIER_PROMPT,
        source="website",
        event_type="web_form",
        sanitised_text="I want a refund and to speak to a human manager immediately.",
    )
    assert resolve_intent_action(esc.parsed.intent) is ActionType.ESCALATE_HUMAN

    # 5. Opt-out -> OPT_OUT_USER -> subsequent event blocked by guardrail
    opt = await classify_message(
        llm,
        model=CLASSIFIER_PROMPT.model_name,
        prompt=CLASSIFIER_PROMPT,
        source="website",
        event_type="web_form",
        sanitised_text="Please unsubscribe me and stop messaging.",
    )
    assert resolve_intent_action(opt.parsed.intent) is ActionType.OPT_OUT_USER
    subsequent = scanner.evaluate_deterministic(
        "Follow up message", is_blacklisted=False, is_opted_out=True
    )
    assert subsequent.verdict is GuardrailVerdict.FAIL
    assert subsequent.verdict_reason is GuardrailReason.OPTED_OUT

    # 6. Duplicate active inquiry within 90 days vs distinct new inquiry (via Jev)
    jev = MockDecisionClient()
    same_eval = await evaluate_duplicate_with_jev(
        decision_client=jev,
        decision_model=DEDUP_PROMPT.model_name,
        existing_texts=["Looking for an AI chatbot for support."],
        sanitised_text="Following up on my earlier chatbot inquiry (same_inquiry_hint).",
        question_key=DEDUP_PROMPT.question_key or "dedup_verdict",
        instructions=DEDUP_PROMPT.system_prompt,
        criteria=DEDUP_PROMPT.criteria,
        confidence_threshold=DEDUP_PROMPT.confidence_threshold,
    )
    assert same_eval.is_duplicate is True

    new_eval = await evaluate_duplicate_with_jev(
        decision_client=jev,
        decision_model=DEDUP_PROMPT.model_name,
        existing_texts=["Looking for an AI chatbot for support."],
        sanitised_text="We now want a separate mobile app build for Q3.",
        question_key=DEDUP_PROMPT.question_key or "dedup_verdict",
        instructions=DEDUP_PROMPT.system_prompt,
        criteria=DEDUP_PROMPT.criteria,
        confidence_threshold=DEDUP_PROMPT.confidence_threshold,
    )
    assert new_eval.is_duplicate is False


async def test_dlq_lifecycle_publishes_required_payload_after_retries() -> None:
    event_id = str(uuid.uuid4())
    attempts = 0
    published: list[tuple[str, str, bytes]] = []

    class _FakeProducer:
        async def publish(self, topic: str, key: str, value: bytes) -> None:
            published.append((topic, key, value))

    class _FakeSession:
        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def get(self, *_args: object, **_kwargs: object) -> None:
            return None

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    async def _always_fail(_session: AsyncSession, _eid: str) -> HandlerResult:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("simulated provider timeout")

    session_factory: async_sessionmaker[AsyncSession] = _FakeSession  # type: ignore[assignment]
    await process_with_retry_and_dlq(
        raw_value=json.dumps({"event_id": event_id}).encode("utf-8"),
        source_topic=RAW_EVENTS_TOPIC,
        session_factory=session_factory,
        producer=_FakeProducer(),
        handler=_always_fail,
        max_retries=3,
    )

    assert attempts == 3
    assert len(published) == 1
    topic, key, raw_payload = published[0]
    assert topic == dlq_topic_for(RAW_EVENTS_TOPIC)
    assert key == event_id
    dlq_body = json.loads(raw_payload.decode("utf-8"))
    assert dlq_body["event_id"] == event_id
    assert dlq_body["source_topic"] == RAW_EVENTS_TOPIC
    assert "simulated provider timeout" in dlq_body["error"]
    assert "timestamp" in dlq_body
