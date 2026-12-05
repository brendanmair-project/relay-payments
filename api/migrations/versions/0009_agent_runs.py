"""agent_runs, agent_steps and agent_actions (REL-69)

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-15

Hard-coded DDL, no imports from `app` (see 0001). Follows docs/architecture/ops-agent.md "Run record" and
docs/architecture/data-model.md. One run per incident (unique `incident_id`); a run is final exactly when it has
`finished_at`; steps are append-only (a trigger rejects UPDATE, and DELETE unless the run itself is being deleted, so
the cascade from a run or an incident still works; TRUNCATE does not fire row triggers); at most one `pending`
action per run (partial unique index).
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE agent_runs (
        id uuid PRIMARY KEY,
        incident_id uuid NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
        status text NOT NULL,
        attempt integer NOT NULL DEFAULT 1,
        lease_expires_at timestamptz,
        severity text,
        cause text,
        confidence text,
        started_at timestamptz NOT NULL DEFAULT now(),
        finished_at timestamptz,
        CONSTRAINT uq_agent_runs_incident_id UNIQUE (incident_id),
        CONSTRAINT ck_agent_runs_status CHECK (status IN ('running','waiting','completed','failed')),
        CONSTRAINT ck_agent_runs_attempt CHECK (attempt >= 1),
        CONSTRAINT ck_agent_runs_severity CHECK (severity IN ('SEV1','SEV2','SEV3')),
        CONSTRAINT ck_agent_runs_cause CHECK (cause IN ('outage','timeouts','mixed','none')),
        CONSTRAINT ck_agent_runs_confidence CHECK (confidence IN ('high','medium','low')),
        CONSTRAINT ck_agent_runs_finished CHECK ((status IN ('completed','failed')) = (finished_at IS NOT NULL))
    )
    """,
    "CREATE INDEX ix_agent_runs_started_at ON agent_runs (started_at DESC)",
    "CREATE INDEX ix_agent_runs_status ON agent_runs (status)",
    """
    CREATE TABLE agent_steps (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        run_id uuid NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE,
        seq integer NOT NULL,
        attempt integer NOT NULL,
        kind text NOT NULL,
        inputs jsonb NOT NULL DEFAULT '{}',
        output jsonb NOT NULL DEFAULT '{}',
        rationale text NOT NULL,
        source text NOT NULL,
        model text,
        fallback_reason text,
        confidence text,
        duration_ms integer NOT NULL DEFAULT 0,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT uq_agent_steps_run_id_seq UNIQUE (run_id, seq),
        CONSTRAINT ck_agent_steps_attempt CHECK (attempt >= 1),
        CONSTRAINT ck_agent_steps_kind CHECK (
            kind IN ('detect','gather','classify','recommend','decision','action_result','note')),
        CONSTRAINT ck_agent_steps_source CHECK (source IN ('rules','model')),
        CONSTRAINT ck_agent_steps_model CHECK ((source = 'model') = (model IS NOT NULL)),
        CONSTRAINT ck_agent_steps_confidence CHECK (confidence IN ('high','medium','low')),
        CONSTRAINT ck_agent_steps_duration_ms CHECK (duration_ms >= 0)
    )
    """,
    # Append-only. In a cascade the parent run row is already deleted when the child trigger runs, so a DELETE is
    # allowed only when the run no longer exists; a direct DELETE (the run still exists) is rejected.
    """
    CREATE FUNCTION agent_steps_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' AND NOT EXISTS (SELECT 1 FROM agent_runs WHERE id = OLD.run_id) THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'agent_steps is append-only: % is not allowed', TG_OP
            USING ERRCODE = 'restrict_violation';
    END
    $$
    """,
    """
    CREATE TRIGGER agent_steps_append_only BEFORE UPDATE OR DELETE ON agent_steps
        FOR EACH ROW EXECUTE FUNCTION agent_steps_append_only()
    """,
    """
    CREATE TABLE agent_actions (
        id uuid PRIMARY KEY,
        run_id uuid NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE,
        kind text NOT NULL,
        params jsonb NOT NULL DEFAULT '{}',
        status text NOT NULL,
        rationale text NOT NULL,
        confidence text NOT NULL,
        proposed_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL,
        decided_at timestamptz,
        decided_by text,
        decision_reason text,
        executed_at timestamptz,
        result jsonb,
        CONSTRAINT ck_agent_actions_kind CHECK (
            kind IN ('triage_incident','hold_processor','redrive_payments','resolve_incident')),
        CONSTRAINT ck_agent_actions_status CHECK (status IN ('pending','executed','failed','rejected','expired')),
        CONSTRAINT ck_agent_actions_confidence CHECK (confidence IN ('high','medium','low'))
    )
    """,
    "CREATE INDEX ix_agent_actions_run_id ON agent_actions (run_id)",
    "CREATE UNIQUE INDEX uq_agent_actions_pending_per_run ON agent_actions (run_id) WHERE status = 'pending'",
]

DOWNGRADE = [
    "DROP TABLE agent_actions",
    "DROP TRIGGER agent_steps_append_only ON agent_steps",
    "DROP FUNCTION agent_steps_append_only()",
    "DROP TABLE agent_steps",
    "DROP TABLE agent_runs",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
