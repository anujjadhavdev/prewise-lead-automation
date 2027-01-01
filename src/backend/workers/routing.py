"""Pure deterministic routing functions shared by workers and the evaluation harness."""

from __future__ import annotations

from dataclasses import dataclass

from backend.db.enums import ActionType, ClassificationIntent, LeadScore


@dataclass(frozen=True)
class ClassificationDecision:
    """Classification result plus deterministic confidence-gate outcome."""

    original_intent: ClassificationIntent
    effective_intent: ClassificationIntent
    confidence: float
    reason: str
    gated: bool


def apply_confidence_gate(
    *,
    intent: ClassificationIntent,
    confidence: float,
    threshold: float,
) -> ClassificationIntent:
    """Force ESCALATION when classification confidence is below the configured threshold."""
    if confidence < threshold:
        return ClassificationIntent.ESCALATION
    return intent


def decide_classification(
    *,
    original_intent: ClassificationIntent,
    confidence: float,
    reason: str,
    threshold: float,
) -> ClassificationDecision:
    """Apply confidence gate while preserving the LLM's original intent in the decision."""
    effective = apply_confidence_gate(
        intent=original_intent,
        confidence=confidence,
        threshold=threshold,
    )
    gated = effective != original_intent
    final_reason = (
        f"Low confidence ({confidence:.2f} < {threshold:.2f}); "
        f"original intent {original_intent.value}: {reason}"
        if gated
        else reason
    )
    return ClassificationDecision(
        original_intent=original_intent,
        effective_intent=effective,
        confidence=confidence,
        reason=final_reason,
        gated=gated,
    )


def resolve_intent_action(intent: ClassificationIntent) -> ActionType | None:
    """Map terminal classification intents to ActionType, or None if it continues to scoring."""
    mapping: dict[ClassificationIntent, ActionType] = {
        ClassificationIntent.OUT_OF_SCOPE: ActionType.DISCARD_OUT_OF_SCOPE,
        ClassificationIntent.OPT_OUT: ActionType.OPT_OUT_USER,
        ClassificationIntent.GREETING: ActionType.SEND_GREETING,
        ClassificationIntent.ESCALATION: ActionType.ESCALATE_HUMAN,
    }
    return mapping.get(intent)


def resolve_score_action(
    *,
    score: LeadScore,
    confidence: float,
    threshold: float,
) -> ActionType:
    """Deterministically map a validated lead score and confidence to an ActionType."""
    if confidence < threshold:
        return ActionType.ESCALATE_HUMAN
    if score == LeadScore.HOT:
        return ActionType.SEND_MEETING_LINK
    if score == LeadScore.WARM:
        return ActionType.SEND_FOLLOW_UP
    return ActionType.PARK_LEAD
