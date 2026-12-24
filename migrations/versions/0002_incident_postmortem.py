"""Incident postmortem: reviews, timeline events and actions, each visible only to its organization."""

from alembic import op

revision = "incident_postmortem_01"
down_revision = "0001"

TABLES = ("incident_reviews", "incident_events", "incident_actions")


def upgrade() -> None:
    op.execute("""
    CREATE TABLE incident_reviews (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        title text NOT NULL,
        severity text NOT NULL CHECK (severity IN ('SEV1', 'SEV2', 'SEV3', 'SEV4')),
        status text NOT NULL DEFAULT 'building' CHECK (status IN ('building', 'ready', 'failed')),
        error text,
        sources jsonb NOT NULL,
        events int NOT NULL DEFAULT 0,
        skipped text[] NOT NULL DEFAULT '{}',
        skipped_count int NOT NULL DEFAULT 0,
        redacted int NOT NULL,
        people text[] NOT NULL DEFAULT '{}',
        leads jsonb NOT NULL DEFAULT '[]',
        report jsonb NOT NULL DEFAULT '{}',
        report_version int NOT NULL DEFAULT 1,
        report_by text,
        draft_status text NOT NULL DEFAULT 'none' CHECK (draft_status IN ('none', 'drafting', 'waiting')),
        draft_run int NOT NULL DEFAULT 0,
        draft jsonb,
        draft_error text,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON incident_reviews (org_id, id DESC);
    CREATE TABLE incident_events (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        incident_id uuid NOT NULL REFERENCES incident_reviews ON DELETE CASCADE,
        number int NOT NULL,
        at timestamptz NOT NULL,
        kind text NOT NULL,
        kind_by text,
        who text NOT NULL,
        body text NOT NULL,
        source text NOT NULL,
        count int NOT NULL,
        last_at timestamptz,
        PRIMARY KEY (incident_id, number)
    );
    CREATE INDEX ON incident_events (org_id);
    CREATE TABLE incident_actions (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        incident_id uuid NOT NULL REFERENCES incident_reviews ON DELETE CASCADE,
        title text NOT NULL,
        owner text,
        due date,
        status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'doing', 'done')),
        event_id text,
        version int NOT NULL DEFAULT 1,
        updated_by text NOT NULL,
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON incident_actions (org_id, id DESC);
    CREATE INDEX ON incident_actions (org_id, id DESC) WHERE status <> 'done';
    CREATE INDEX ON incident_actions (incident_id);
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_organization ON {table} TO app
            USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
        """)


def downgrade() -> None:
    op.execute(f"DROP TABLE {', '.join(reversed(TABLES))}")
