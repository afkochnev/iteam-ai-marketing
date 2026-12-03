"""Immutable, versioned analysis interpretations; preserve legacy evidence identity."""

import sqlalchemy as sa

from alembic import op

revision = "20261203_0043"
down_revision = "20261202_0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in ("analysis_context_digest", "input_snapshot_digest"):
        op.add_column("marketing_feedback_analyses", sa.Column(column, sa.String(64)))
    op.add_column(
        "marketing_feedback_analyses", sa.Column("analysis_context_version", sa.Integer())
    )
    op.add_column("marketing_feedback_analyses", sa.Column("parent_analysis_id", sa.UUID()))
    for column in ("requested_by_user_id", "model_requests_authorized_by_user_id"):
        op.add_column("marketing_feedback_analyses", sa.Column(column, sa.UUID()))
        op.create_foreign_key(
            "fk_analysis_" + column,
            "marketing_feedback_analyses",
            "users",
            [column],
            ["id"],
        )
    op.add_column(
        "marketing_feedback_analyses",
        sa.Column("model_requests_authorized_at", sa.DateTime(timezone=True)),
    )
    op.add_column("marketing_feedback_analyses", sa.Column("model_request_limit", sa.Integer()))
    op.add_column(
        "marketing_feedback_analyses",
        sa.Column("model_requests_used", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_foreign_key(
        "fk_analysis_parent",
        "marketing_feedback_analyses",
        "marketing_feedback_analyses",
        ["parent_analysis_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    # No UPDATE/backfill: a legacy row cannot acquire a context it never froze.
    op.drop_index("uq_analysis_campaign_evidence", table_name="marketing_feedback_analyses")
    op.create_index(
        "uq_analysis_campaign_evidence",
        "marketing_feedback_analyses",
        ["campaign_id", "evidence_fingerprint"],
        unique=True,
        postgresql_where=sa.text(
            "evidence_fingerprint IS NOT NULL AND analysis_context_digest IS NULL"
        ),
    )
    op.create_index(
        "uq_analysis_campaign_evidence_context",
        "marketing_feedback_analyses",
        ["campaign_id", "evidence_fingerprint", "analysis_context_digest"],
        unique=True,
        postgresql_where=sa.text("analysis_context_digest IS NOT NULL"),
    )
    op.create_check_constraint(
        op.f("ck_analysis_context_complete"),
        "marketing_feedback_analyses",
        "(analysis_context_digest IS NULL AND analysis_context_version IS NULL "
        "AND input_snapshot_digest IS NULL) OR "
        "(analysis_context_digest IS NOT NULL AND analysis_context_version IS NOT NULL "
        "AND analysis_context_version > 0 "
        "AND input_snapshot_digest IS NOT NULL AND evidence_fingerprint IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_analysis_model_consent"),
        "marketing_feedback_analyses",
        "model_requests_used >= 0 AND ((model_request_limit IS NULL AND "
        "model_requests_authorized_by_user_id IS NULL AND model_requests_authorized_at IS NULL "
        "AND model_requests_used = 0) OR (model_request_limit IS NOT NULL "
        "AND model_request_limit = 2 AND "
        "model_requests_authorized_by_user_id IS NOT NULL "
        "AND model_requests_authorized_at IS NOT NULL "
        "AND model_requests_used <= model_request_limit))",
    )
    op.execute("""
        CREATE FUNCTION protect_analysis_frozen_input() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.analysis_context_digest IS NOT NULL AND (
                NEW.campaign_id IS DISTINCT FROM OLD.campaign_id OR
                NEW.input_snapshot IS DISTINCT FROM OLD.input_snapshot OR
                NEW.evidence_fingerprint IS DISTINCT FROM OLD.evidence_fingerprint OR
                NEW.analysis_context_digest IS DISTINCT FROM OLD.analysis_context_digest OR
                NEW.analysis_context_version IS DISTINCT FROM OLD.analysis_context_version OR
                NEW.input_snapshot_digest IS DISTINCT FROM OLD.input_snapshot_digest OR
                NEW.parent_analysis_id IS DISTINCT FROM OLD.parent_analysis_id OR
                NEW.requested_by_user_id IS DISTINCT FROM OLD.requested_by_user_id OR
                NEW.strategy_version IS DISTINCT FROM OLD.strategy_version OR
                NEW.task_id IS DISTINCT FROM OLD.task_id
            ) THEN
                RAISE EXCEPTION 'Analysis input and interpretation identity are immutable'
                    USING ERRCODE = '23514';
            END IF;
            IF OLD.model_request_limit IS NOT NULL AND (
                NEW.model_request_limit IS DISTINCT FROM OLD.model_request_limit OR
                NEW.model_requests_authorized_by_user_id
                    IS DISTINCT FROM OLD.model_requests_authorized_by_user_id OR
                NEW.model_requests_authorized_at
                    IS DISTINCT FROM OLD.model_requests_authorized_at OR
                NEW.model_requests_used < OLD.model_requests_used
            ) THEN
                RAISE EXCEPTION 'Analysis model cost consent and consumed budget cannot be reset'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER analysis_frozen_input_immutable BEFORE UPDATE ON
        marketing_feedback_analyses FOR EACH ROW EXECUTE FUNCTION protect_analysis_frozen_input()
    """)


def downgrade() -> None:
    # Returning to evidence-only uniqueness must never silently discard reports.
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM marketing_feedback_analyses
                WHERE analysis_context_digest IS NOT NULL) THEN
                RAISE EXCEPTION 'Cannot downgrade: versioned interpretation or cost consent exists';
            END IF;
            IF EXISTS (SELECT 1 FROM marketing_feedback_analyses
                WHERE evidence_fingerprint IS NOT NULL
                GROUP BY campaign_id, evidence_fingerprint HAVING count(*) > 1) THEN
                RAISE EXCEPTION 'Cannot downgrade: multiple immutable interpretations exist';
            END IF;
        END $$
    """)
    op.execute("DROP TRIGGER analysis_frozen_input_immutable ON marketing_feedback_analyses")
    op.execute("DROP FUNCTION protect_analysis_frozen_input()")
    # Older rehearsal contexts supplied a naming convention; direct migration
    # contexts did not. Resolve the two exact historical spellings, and require
    # one real constraint rather than masking a missing integrity boundary.
    names = {
        item["name"]
        for item in sa.inspect(op.get_bind()).get_check_constraints("marketing_feedback_analyses")
    }
    for name in ("ck_analysis_context_complete", "ck_analysis_model_consent"):
        matches = names & {name, f"ck_marketing_feedback_analyses_{name}"}
        if len(matches) != 1:
            raise RuntimeError(f"Expected exactly one analysis constraint: {name}")
        op.drop_constraint(op.f(matches.pop()), "marketing_feedback_analyses", type_="check")
    op.drop_index("uq_analysis_campaign_evidence_context", table_name="marketing_feedback_analyses")
    op.drop_index("uq_analysis_campaign_evidence", table_name="marketing_feedback_analyses")
    op.create_index(
        "uq_analysis_campaign_evidence",
        "marketing_feedback_analyses",
        ["campaign_id", "evidence_fingerprint"],
        unique=True,
        postgresql_where=sa.text("evidence_fingerprint IS NOT NULL"),
    )
    op.drop_constraint("fk_analysis_parent", "marketing_feedback_analyses", type_="foreignkey")
    for column in ("requested_by_user_id", "model_requests_authorized_by_user_id"):
        op.drop_constraint(
            "fk_analysis_" + column, "marketing_feedback_analyses", type_="foreignkey"
        )
    for column in (
        "parent_analysis_id",
        "input_snapshot_digest",
        "analysis_context_version",
        "analysis_context_digest",
        "requested_by_user_id",
        "model_requests_authorized_by_user_id",
        "model_requests_authorized_at",
        "model_request_limit",
        "model_requests_used",
    ):
        op.drop_column("marketing_feedback_analyses", column)
