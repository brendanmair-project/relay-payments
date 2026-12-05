"""routing_holds, the routed reason `held`, and agent_actions.model_wording (REL-71)

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-15

Hard-coded DDL, no imports from `app` (see 0001). Follows docs/architecture/ops-agent.md and ADR-0019.

- `routing_holds`: a hold lasts more than 0 and at most 60 minutes. "Active" cannot be written with `now()` in an index
  predicate, so the unique index covers `lifted_at IS NULL`: at most one hold is open at a time. A hold that ended by
  time is closed (`lifted_at = ends_at`, `lifted_by = 'expired'`) by the agent loop, and by the hold action before it
  inserts a new one; routing treats a hold as active only while `ends_at > now()`.
- The `payment_events` reason CHECK is dropped and recreated with `held` added (as 0007 did for `adaptive`). The
  downgrade first rewrites any `held` event to `initial`, with the append-only trigger off for that one statement.
- `agent_actions.model_wording`: the model's wording kept apart from the rules rationale (ADR-0019 decision 8).
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

BASE_REASONS = (
    "'initial','failover','retry','static','adaptive','insufficient_funds','do_not_honor','card_expired',"
    "'timeout','outage','capture_failed','stale_attempt','after_timeout'"
)


def _recreate(reasons: str) -> list[str]:
    return [
        "ALTER TABLE payment_events DROP CONSTRAINT ck_payment_events_reason",
        "ALTER TABLE payment_events ADD CONSTRAINT ck_payment_events_reason "
        f"CHECK (reason IS NULL OR reason IN ({reasons}))",
    ]


UPGRADE = [
    """
    CREATE TABLE routing_holds (
        id uuid PRIMARY KEY,
        processor text NOT NULL,
        starts_at timestamptz NOT NULL,
        ends_at timestamptz NOT NULL,
        lifted_at timestamptz,
        lifted_by text,
        action_id uuid REFERENCES agent_actions (id) ON DELETE SET NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ck_routing_holds_processor CHECK (processor IN ('A','B')),
        CONSTRAINT ck_routing_holds_window CHECK (
            ends_at > starts_at AND ends_at <= starts_at + interval '60 minutes')
    )
    """,
    "CREATE UNIQUE INDEX uq_routing_holds_active ON routing_holds ((true)) WHERE lifted_at IS NULL",
    "CREATE INDEX ix_routing_holds_ends_at ON routing_holds (ends_at DESC)",
    *_recreate(BASE_REASONS + ",'held'"),
    "ALTER TABLE agent_actions ADD COLUMN model_wording text",
]
DOWNGRADE = [
    "ALTER TABLE agent_actions DROP COLUMN model_wording",
    "ALTER TABLE payment_events DISABLE TRIGGER payment_events_append_only",
    "UPDATE payment_events SET reason = 'initial' WHERE reason = 'held'",
    "ALTER TABLE payment_events ENABLE TRIGGER payment_events_append_only",
    *_recreate(BASE_REASONS),
    "DROP TABLE routing_holds",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
