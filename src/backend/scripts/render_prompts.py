"""Generate prompts/CONSTRUCTED_PROMPTS.md showing exact wire payloads sent to OpenRouter.

Run manually (`make render-prompts`), in CI, or during deployment/startup so the
rendered prompt snapshot always matches the live manifests and Pydantic schemas.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from backend.llm.protocol import ClassificationOutput, LeadScoringOutput
from backend.llm.sanitization import wrap_untrusted_data
from backend.llm.tasks import REASONING_TASK_MAX_TOKENS
from backend.prompts import PromptSpec, load_prompt

DEFAULT_PROMPTS_DIR = Path("prompts")
DEFAULT_OUTPUT_PATH = Path("prompts/CONSTRUCTED_PROMPTS.md")
SAMPLE_MESSAGE = (
    "Hi, I am VP Operations at Acme Ops. We have a $25k budget to launch an AI "
    "chatbot this month. Reach me at [REDACTED_EMAIL]."
)


def _jev_payload(prompt: PromptSpec, state: dict[str, object]) -> dict[str, Any]:
    key = prompt.question_key or prompt.stage
    return {
        "model": prompt.model_name,
        "state": state,
        "questions": {
            key: {
                "type": "choice",
                "instructions": prompt.system_prompt,
                "criteria": prompt.criteria,
            }
        },
    }


def _chat_payload(
    prompt: PromptSpec,
    *,
    user_content: str,
    response_model: type[BaseModel],
    max_tokens: int,
) -> dict[str, Any]:
    return {
        "model": prompt.model_name,
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": prompt.system_prompt},
            {"role": "user", "content": user_content},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": response_model.__name__,
                "strict": True,
                "schema": response_model.model_json_schema(),
            },
        },
    }


def render_constructed_prompts(prompts_dir: Path = DEFAULT_PROMPTS_DIR) -> str:
    """Build the full Markdown document of exact OpenRouter wire payloads."""
    gr = load_prompt(prompts_dir / "guardrails" / "fast-v1.json")
    cls_jev = load_prompt(prompts_dir / "classifier" / "jev-gate-v1.json")
    cls_llm = load_prompt(prompts_dir / "classifier" / "intent-cot-v2.json")
    dedup = load_prompt(prompts_dir / "dedup" / "active-lead-v1.json")
    score = load_prompt(prompts_dir / "scoring" / "lead-rubric-cot-v2.json")

    wrapped = wrap_untrusted_data(SAMPLE_MESSAGE)
    cls_user = cls_llm.render_user_prompt(
        source="website",
        event_type="web_form",
        text=wrapped,
    )
    score_user = score.render_user_prompt(
        source="website",
        text=wrapped,
    )

    sections: list[tuple[str, str, str, dict[str, Any]]] = [
        (
            "1. Guardrails Security Gate (Jev Decisions API)",
            "POST https://openrouter.ai/api/v1/decisions",
            "prompts/guardrails/fast-v1.json -> fast-v1.md",
            _jev_payload(gr, {"message": SAMPLE_MESSAGE}),
        ),
        (
            "2A. Classifier Fast Gate (Jev Decisions API)",
            "POST https://openrouter.ai/api/v1/decisions",
            "prompts/classifier/jev-gate-v1.json -> jev-gate-v1.md",
            _jev_payload(
                cls_jev,
                {"source": "website", "event_type": "web_form", "message": SAMPLE_MESSAGE},
            ),
        ),
        (
            "2B. Classifier Reasoning LLM (Chat Completions + Strict JSON Schema)",
            "POST https://openrouter.ai/api/v1/chat/completions",
            "prompts/classifier/intent-cot-v2.json -> intent-cot-v2.md",
            _chat_payload(
                cls_llm,
                user_content=cls_user,
                response_model=ClassificationOutput,
                max_tokens=REASONING_TASK_MAX_TOKENS,
            ),
        ),
        (
            "3. 90-Day Active-Lead Deduplication (Jev Decisions API)",
            "POST https://openrouter.ai/api/v1/decisions",
            "prompts/dedup/active-lead-v1.json -> active-lead-v1.md",
            _jev_payload(
                dedup,
                {
                    "existing_active_leads": [
                        "Hi, we run an e-commerce store and are looking for an AI chatbot for customer support."
                    ],
                    "new_message": SAMPLE_MESSAGE,
                },
            ),
        ),
        (
            "4. Qualification, Extraction & Scoring (Chat Completions + Strict JSON Schema)",
            "POST https://openrouter.ai/api/v1/chat/completions",
            "prompts/scoring/lead-rubric-cot-v2.json -> lead-rubric-cot-v2.md",
            _chat_payload(
                score,
                user_content=score_user,
                response_model=LeadScoringOutput,
                max_tokens=REASONING_TASK_MAX_TOKENS,
            ),
        ),
    ]

    lines = [
        "# Constructed Wire Payloads (Auto-Generated)",
        "",
        "Generated by `python -m backend.scripts.render_prompts` (`make render-prompts`).",
        "Do not edit manually; re-run after changing any prompt manifest, `.md` file, or Pydantic schema.",
        "",
        f"Sample sanitized message: `{SAMPLE_MESSAGE}`",
        "",
    ]
    for title, endpoint, source_ref, payload in sections:
        lines.extend(
            [
                f"## {title}",
                "",
                f"- **Endpoint:** `{endpoint}`",
                f"- **Source:** `{source_ref}`",
                "",
                "```json",
                json.dumps(payload, indent=2),
                "```",
                "",
            ]
        )
    return "\n".join(lines)


def write_constructed_prompts(
    *,
    prompts_dir: Path = DEFAULT_PROMPTS_DIR,
    output_path: Path = DEFAULT_OUTPUT_PATH,
) -> Path:
    """Render and write CONSTRUCTED_PROMPTS.md to disk."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_constructed_prompts(prompts_dir), encoding="utf-8")
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Render exact constructed model payloads.")
    parser.add_argument("--prompts-dir", type=Path, default=DEFAULT_PROMPTS_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    args = parser.parse_args()
    out = write_constructed_prompts(prompts_dir=args.prompts_dir, output_path=args.output)
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
