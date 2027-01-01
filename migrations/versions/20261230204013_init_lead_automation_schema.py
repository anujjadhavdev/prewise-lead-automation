"""Initial 10-table lead automation schema.

Revision ID: 20261230204013
Revises:
Create Date: 2026-12-30 20:40:13
"""

from __future__ import annotations

from pathlib import Path

import sqlparse
from alembic import op

revision = "20261230204013"
down_revision = None
branch_labels = None
depends_on = None

_SQL_DIR = Path(__file__).resolve().parents[1] / "sql"


def upgrade() -> None:
    sql = (_SQL_DIR / "0001_init_lead_automation_schema.sql").read_text(encoding="utf-8")
    for statement in sqlparse.split(sql):
        if statement.strip():
            op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_leads_set_updated_at ON leads")
    op.execute("DROP TRIGGER IF EXISTS trg_events_set_updated_at ON events")
    op.execute("DROP TRIGGER IF EXISTS trg_users_set_updated_at ON users")
    op.execute("DROP FUNCTION IF EXISTS set_updated_at()")
    op.execute("DROP TABLE IF EXISTS llm_usage_logs")
    op.execute("DROP TABLE IF EXISTS outbound_messages")
    op.execute("DROP TABLE IF EXISTS event_actions")
    op.execute("DROP TABLE IF EXISTS leads")
    op.execute("DROP TABLE IF EXISTS event_classifications")
    op.execute("DROP TABLE IF EXISTS event_guardrails")
    op.execute("DROP TABLE IF EXISTS events")
    op.execute("DROP TABLE IF EXISTS employees")
    op.execute("DROP TABLE IF EXISTS user_contacts")
    op.execute("DROP TABLE IF EXISTS users")
    for enum_name in (
        "outbound_status",
        "outbound_channel",
        "action_type",
        "lead_owner_type",
        "lead_score",
        "lead_status",
        "classification_intent",
        "contact_type",
        "guardrail_reason",
        "guardrail_verdict",
        "event_status",
        "event_type",
        "lead_source",
    ):
        op.execute(f"DROP TYPE IF EXISTS {enum_name}")
