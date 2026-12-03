"""Immutable experiment evaluation plans and descriptive outcomes; no backfill."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "20261203_0045"
down_revision = "20261203_0044"
branch_labels = None
depends_on = None

TABLES = (
    "experiment_evaluation_plans",
    "experiment_evaluation_approvals",
    "experiment_evaluation_results",
)


def upgrade() -> None:
    op.create_table(
        TABLES[0],
        sa.Column("id", pg.UUID(), primary_key=True),
        sa.Column(
            "experiment_id",
            pg.UUID(),
            sa.ForeignKey("marketing_experiments.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("plan_snapshot", pg.JSONB(), nullable=False),
        sa.Column("plan_hash", sa.String(64), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column(
            "created_by", pg.UUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("experiment_id", "revision"),
    )
    op.create_table(
        TABLES[1],
        sa.Column(
            "experiment_id",
            pg.UUID(),
            sa.ForeignKey("marketing_experiments.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column(
            "plan_id",
            pg.UUID(),
            sa.ForeignKey(f"{TABLES[0]}.id", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
        sa.Column("plan_hash", sa.String(64), nullable=False),
        sa.Column(
            "approved_by", pg.UUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("measurement_deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("baseline_evidence", pg.JSONB(), nullable=False),
    )
    op.create_table(
        TABLES[2],
        sa.Column(
            "experiment_id",
            pg.UUID(),
            sa.ForeignKey("marketing_experiments.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column(
            "plan_id",
            pg.UUID(),
            sa.ForeignKey(f"{TABLES[0]}.id", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
        sa.Column("result", pg.JSONB(), nullable=False),
    )
    op.execute("""
        CREATE FUNCTION immutable_experiment_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Experiment evaluation evidence is immutable' USING ERRCODE='23514';
        END $$
    """)
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER immutable_experiment_evidence BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION immutable_experiment_evidence()"
        )
    op.execute("""
        CREATE FUNCTION validate_experiment_evaluation_insert() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE experiment marketing_experiments; plan experiment_evaluation_plans;
            approval experiment_evaluation_approvals; last_revision integer;
        BEGIN
            SELECT * INTO experiment FROM marketing_experiments
                WHERE id=NEW.experiment_id FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'Experiment not found' USING ERRCODE='23514'; END IF;
            IF TG_TABLE_NAME='experiment_evaluation_plans' THEN
                SELECT coalesce(max(revision),0) INTO last_revision
                    FROM experiment_evaluation_plans WHERE experiment_id=NEW.experiment_id;
                IF experiment.status <> 'DRAFT' OR NEW.revision <> last_revision+1
                    OR EXISTS (SELECT 1 FROM experiment_evaluation_approvals
                        WHERE experiment_id=NEW.experiment_id) THEN
                    RAISE EXCEPTION 'Plan revisions require a DRAFT and the next revision'
                        USING ERRCODE='23514';
                END IF;
                NEW.plan_hash := encode(sha256(convert_to(NEW.plan_snapshot::text,'UTF8')),'hex');
            ELSIF TG_TABLE_NAME='experiment_evaluation_approvals' THEN
                SELECT * INTO plan FROM experiment_evaluation_plans WHERE id=NEW.plan_id;
                IF plan.id IS NULL OR plan.experiment_id <> experiment.id
                    OR plan.plan_hash <> NEW.plan_hash OR experiment.status <> 'DRAFT'
                    OR EXISTS (SELECT 1 FROM experiment_evaluation_plans
                        WHERE experiment_id=experiment.id AND revision>plan.revision) THEN
                    RAISE EXCEPTION 'Approval requires the exact latest DRAFT plan'
                        USING ERRCODE='23514';
                END IF;
            ELSE
                SELECT * INTO approval FROM experiment_evaluation_approvals
                    WHERE experiment_id=NEW.experiment_id;
                IF approval.experiment_id IS NULL OR approval.plan_id <> NEW.plan_id
                    OR experiment.status <> 'RUNNING'
                    OR NEW.result->>'outcome' IS NULL
                    OR NEW.result->>'outcome' NOT IN ('MET','NOT_MET','INSUFFICIENT_DATA')
                    OR NEW.result->>'causal_effect_status' IS DISTINCT FROM 'NOT_ESTABLISHED'
                    OR NEW.result->>'plan_hash' IS DISTINCT FROM approval.plan_hash THEN
                    RAISE EXCEPTION 'Evaluation requires approved descriptive evidence'
                        USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$
    """)
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER validate_experiment_evaluation_insert BEFORE INSERT ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION validate_experiment_evaluation_insert()"
        )
    op.execute("""
        CREATE FUNCTION protect_approved_experiment_inputs() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE eid uuid; frozen boolean;
        BEGIN
            IF TG_TABLE_NAME='marketing_experiments' THEN eid:=OLD.id;
            ELSIF TG_OP='DELETE' THEN eid:=OLD.experiment_id;
            ELSE eid:=NEW.experiment_id; END IF;
            IF TG_TABLE_NAME='marketing_experiment_publications' THEN
                IF TG_OP='UPDATE' AND OLD.experiment_id IS DISTINCT FROM NEW.experiment_id
                    THEN
                    RAISE EXCEPTION 'Experiment membership cannot move between parents'
                        USING ERRCODE='23514';
                END IF;
            END IF;
            PERFORM 1 FROM marketing_experiments WHERE id=eid FOR UPDATE;
            SELECT EXISTS (SELECT 1 FROM experiment_evaluation_approvals WHERE experiment_id=eid)
                INTO frozen;
            IF NOT frozen THEN
                IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
            END IF;
            IF TG_TABLE_NAME<>'marketing_experiments' OR TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Approved experiment membership is immutable' USING ERRCODE='23514';
            END IF;
            IF (NEW.campaign_id,NEW.source_optimization_action_id,
                NEW.hypothesis,NEW.proposed_change,
                NEW.success_metric,NEW.minimum_observation_requirement,NEW.baseline_start,
                NEW.baseline_end,NEW.experiment_start,NEW.experiment_end,NEW.created_by_user_id)
                IS DISTINCT FROM
                (OLD.campaign_id,OLD.source_optimization_action_id,OLD.hypothesis,OLD.proposed_change,
                OLD.success_metric,OLD.minimum_observation_requirement,OLD.baseline_start,
                OLD.baseline_end,OLD.experiment_start,OLD.experiment_end,OLD.created_by_user_id)
                OR (OLD.approved_at IS NOT NULL AND
                    (NEW.approved_at,NEW.approved_by_user_id) IS DISTINCT FROM
                    (OLD.approved_at,OLD.approved_by_user_id))
                OR (OLD.status IN ('COMPLETED','CANCELLED') AND NEW IS DISTINCT FROM OLD)
                OR (OLD.status<>'DRAFT' AND NEW.status='DRAFT') THEN
                RAISE EXCEPTION 'Approved experiment inputs are immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER protect_approved_experiment_inputs BEFORE UPDATE OR DELETE ON "
        "marketing_experiments FOR EACH ROW EXECUTE FUNCTION protect_approved_experiment_inputs()"
    )
    op.execute(
        "CREATE TRIGGER protect_approved_experiment_inputs BEFORE INSERT OR UPDATE OR DELETE ON "
        "marketing_experiment_publications FOR EACH ROW "
        "EXECUTE FUNCTION protect_approved_experiment_inputs()"
    )
    op.execute("""
        CREATE FUNCTION require_formal_decision_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.result IN ('SUPPORTED','NOT_SUPPORTED') AND NOT EXISTS (
                SELECT 1 FROM experiment_evaluation_results r
                JOIN hypothesis_experiments h ON h.experiment_id=r.experiment_id
                WHERE h.version_id=NEW.version_id
                    AND NEW.experiment_results ? r.experiment_id::text
                    AND r.result->>'outcome' IN ('MET','NOT_MET')
            ) THEN
                RAISE EXCEPTION 'Conclusive decision requires sufficient formal experiment evidence'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER require_formal_decision_evidence BEFORE INSERT ON hypothesis_decisions "
        "FOR EACH ROW EXECUTE FUNCTION require_formal_decision_evidence()"
    )


def downgrade() -> None:
    op.execute(
        "LOCK TABLE experiment_evaluation_plans, experiment_evaluation_approvals, "
        "experiment_evaluation_results IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM experiment_evaluation_plans)
                OR EXISTS (SELECT 1 FROM experiment_evaluation_approvals)
                OR EXISTS (SELECT 1 FROM experiment_evaluation_results) THEN
                RAISE EXCEPTION 'Cannot downgrade: experiment evaluation history exists';
            END IF;
        END $$
    """)
    for table in ("marketing_experiments", "marketing_experiment_publications"):
        op.execute(f"DROP TRIGGER protect_approved_experiment_inputs ON {table}")
    op.execute("DROP TRIGGER require_formal_decision_evidence ON hypothesis_decisions")
    op.execute("DROP FUNCTION require_formal_decision_evidence()")
    for table in reversed(TABLES):
        op.drop_table(table)
    for name in (
        "protect_approved_experiment_inputs",
        "validate_experiment_evaluation_insert",
        "immutable_experiment_evidence",
    ):
        op.execute(f"DROP FUNCTION {name}()")
