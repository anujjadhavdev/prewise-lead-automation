-- Single clean v0 schema for Agentic Lead Automation (PostgreSQL / Supabase compatible).

-- 1. Enums
CREATE TYPE lead_source AS ENUM ('instagram', 'website', 'x');
CREATE TYPE event_type AS ENUM ('dm', 'comment', 'web_form');
CREATE TYPE event_status AS ENUM ('received', 'queued', 'processed', 'failed', 'ignored');
CREATE TYPE guardrail_verdict AS ENUM ('PASS', 'FAIL');
CREATE TYPE guardrail_reason AS ENUM ('NONE', 'PROMPT_INJECTION', 'PROFANITY', 'BLACKLISTED', 'OPTED_OUT');
CREATE TYPE contact_type AS ENUM ('email', 'phone', 'instagram_id', 'x_id');
CREATE TYPE classification_intent AS ENUM ('LEAD_INQUIRY', 'GREETING', 'ESCALATION', 'OPT_OUT', 'OUT_OF_SCOPE');
CREATE TYPE lead_status AS ENUM ('NEW', 'SCORED', 'FOLLOW_UP_SENT', 'HANDED_OVER', 'CLOSED');
CREATE TYPE lead_score AS ENUM ('HOT', 'WARM', 'COLD');
CREATE TYPE lead_owner_type AS ENUM ('AI_AGENT', 'HUMAN');
CREATE TYPE action_type AS ENUM (
    'SKIP_DUPLICATE',
    'SEND_MEETING_LINK',
    'SEND_FOLLOW_UP',
    'SEND_NURTURE',
    'PARK_LEAD',
    'SEND_GREETING',
    'ESCALATE_HUMAN',
    'OPT_OUT_USER',
    'BLOCKED_BY_GUARDRAIL',
    'DISCARD_OUT_OF_SCOPE'
);
CREATE TYPE outbound_channel AS ENUM ('INSTAGRAM_DM', 'EMAIL', 'WHATSAPP');
CREATE TYPE outbound_status AS ENUM ('PENDING', 'SENT', 'FAILED', 'SKIPPED');

-- 2. Tables
CREATE TABLE users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    full_name text,
    is_opted_out boolean NOT NULL DEFAULT false,
    is_blacklisted boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE user_contacts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    contact_type contact_type NOT NULL,
    source_account_id text,
    value text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chk_user_contacts_ig_account_id CHECK (
        contact_type <> 'instagram_id' OR source_account_id IS NOT NULL
    )
);

CREATE TABLE employees (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    full_name text NOT NULL,
    email text NOT NULL UNIQUE,
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid REFERENCES users(id) ON DELETE SET NULL,
    idempotency_key text NOT NULL UNIQUE,
    source lead_source NOT NULL,
    event_type event_type NOT NULL,
    source_account_id text,
    external_event_id text NOT NULL,
    external_timestamp timestamptz NOT NULL,
    raw_payload jsonb NOT NULL,
    status event_status NOT NULL DEFAULT 'received',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE event_guardrails (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id uuid NOT NULL UNIQUE REFERENCES events(id) ON DELETE CASCADE,
    sanitised_text text NOT NULL,
    pii_entities jsonb NOT NULL DEFAULT '[]'::jsonb,
    injection_score double precision NOT NULL DEFAULT 0.0,
    verdict guardrail_verdict NOT NULL,
    verdict_reason guardrail_reason NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chk_event_guardrails_injection_score CHECK (
        injection_score >= 0.0 AND injection_score <= 1.0
    ),
    CONSTRAINT chk_event_guardrails_verdict_reason CHECK (
        (verdict = 'PASS' AND verdict_reason = 'NONE')
        OR (verdict = 'FAIL' AND verdict_reason <> 'NONE')
    )
);

CREATE TABLE event_classifications (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id uuid NOT NULL UNIQUE REFERENCES events(id) ON DELETE CASCADE,
    intent classification_intent NOT NULL,
    confidence double precision NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
    reason text NOT NULL,
    model_name text NOT NULL,
    prompt_version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE leads (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id uuid NOT NULL UNIQUE REFERENCES events(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source lead_source NOT NULL,
    status lead_status NOT NULL DEFAULT 'NEW',
    score lead_score,
    score_reason text,
    score_confidence double precision CHECK (
        score_confidence IS NULL OR (score_confidence >= 0.0 AND score_confidence <= 1.0)
    ),
    score_signals jsonb NOT NULL DEFAULT '[]'::jsonb,
    scoring_model_name text,
    scoring_prompt_version text,
    extracted_fields jsonb NOT NULL DEFAULT '{}'::jsonb,
    owner_type lead_owner_type NOT NULL DEFAULT 'AI_AGENT',
    assigned_employee_id uuid REFERENCES employees(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chk_leads_owner_employee CHECK (
        (owner_type = 'AI_AGENT' AND assigned_employee_id IS NULL)
        OR (owner_type = 'HUMAN' AND assigned_employee_id IS NOT NULL)
    )
);

CREATE TABLE event_actions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id uuid NOT NULL UNIQUE REFERENCES events(id) ON DELETE CASCADE,
    classification_id uuid UNIQUE REFERENCES event_classifications(id) ON DELETE SET NULL,
    lead_id uuid REFERENCES leads(id) ON DELETE SET NULL,
    action_type action_type NOT NULL,
    assigned_employee_id uuid REFERENCES employees(id) ON DELETE SET NULL,
    reason text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE outbound_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id uuid NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    lead_id uuid REFERENCES leads(id) ON DELETE SET NULL,
    channel outbound_channel NOT NULL,
    recipient text NOT NULL,
    cc_employee_id uuid REFERENCES employees(id) ON DELETE SET NULL,
    template_id text,
    body text NOT NULL,
    status outbound_status NOT NULL DEFAULT 'PENDING',
    sent_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE llm_usage_logs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id uuid REFERENCES events(id) ON DELETE SET NULL,
    stage text NOT NULL,
    model_name text NOT NULL,
    prompt_version text NOT NULL,
    latency_ms double precision NOT NULL DEFAULT 0.0,
    prompt_tokens integer NOT NULL DEFAULT 0,
    completion_tokens integer NOT NULL DEFAULT 0,
    cached_tokens integer NOT NULL DEFAULT 0,
    cost_usd double precision NOT NULL DEFAULT 0.0,
    retry_count integer NOT NULL DEFAULT 0,
    success boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 3. Indexes on FKs and hot query paths
CREATE UNIQUE INDEX uq_user_contacts_identity
    ON user_contacts(contact_type, COALESCE(source_account_id, ''), value);
CREATE INDEX idx_user_contacts_user_id ON user_contacts(user_id);
CREATE INDEX idx_events_user_id ON events(user_id);
CREATE INDEX idx_events_status ON events(status);
CREATE INDEX idx_leads_user_id_created_at ON leads(user_id, created_at DESC);
CREATE INDEX idx_leads_assigned_employee_id ON leads(assigned_employee_id);
CREATE INDEX idx_event_actions_classification_id ON event_actions(classification_id);
CREATE INDEX idx_event_actions_lead_id ON event_actions(lead_id);
CREATE INDEX idx_event_actions_assigned_employee_id ON event_actions(assigned_employee_id);
CREATE INDEX idx_outbound_messages_event_id ON outbound_messages(event_id);
CREATE INDEX idx_outbound_messages_lead_id ON outbound_messages(lead_id);
CREATE INDEX idx_outbound_messages_cc_employee_id ON outbound_messages(cc_employee_id);
CREATE INDEX idx_outbound_messages_event_sent_at
    ON outbound_messages(event_id, sent_at DESC)
    WHERE status = 'SENT';
CREATE INDEX idx_llm_usage_logs_stage_created_at
    ON llm_usage_logs(stage, created_at DESC);

-- 4. DB-level updated_at triggers
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_users_set_updated_at
    BEFORE UPDATE ON users
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_events_set_updated_at
    BEFORE UPDATE ON events
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER trg_leads_set_updated_at
    BEFORE UPDATE ON leads
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- 5. Enable RLS and revoke PostgREST anon/authenticated privileges where present
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_contacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE employees ENABLE ROW LEVEL SECURITY;
ALTER TABLE events ENABLE ROW LEVEL SECURITY;
ALTER TABLE event_guardrails ENABLE ROW LEVEL SECURITY;
ALTER TABLE event_classifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE leads ENABLE ROW LEVEL SECURITY;
ALTER TABLE event_actions ENABLE ROW LEVEL SECURITY;
ALTER TABLE outbound_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE llm_usage_logs ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon';
        EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM authenticated';
        EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM authenticated';
    END IF;
END
$$;

-- 6. Seed initial employee pool (static 3 rows)
INSERT INTO employees (full_name, email, is_active) VALUES
    ('Aarav Mehta', 'aarav@prewise.example.com', true),
    ('Priya Nair', 'priya@prewise.example.com', true),
    ('Rohan Kapoor', 'rohan@prewise.example.com', true)
ON CONFLICT (email) DO NOTHING;
