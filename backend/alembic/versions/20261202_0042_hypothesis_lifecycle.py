"""Add append-only hypothesis lifecycle, evidence and exact experiment subjects.

No legacy identity, version, analysis or experiment is rewritten or auto-approved.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "20261202_0042"
down_revision = "20261128_0041"
branch_labels = None
depends_on = None

RECORDS = (
    "hypothesis_events",
    "hypothesis_analysis_sources",
    "hypothesis_experiments",
    "hypothesis_decisions",
    "hypothesis_decision_experiments",
    "hypothesis_decision_analyses",
)


def identifier(name: str, target: str | None = None, *, primary: bool = False) -> sa.Column:
    args = [sa.ForeignKey(target, ondelete="RESTRICT")] if target else []
    return sa.Column(name, sa.Uuid(), *args, primary_key=primary, nullable=False)


def timestamp() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    # Supporting compound FK target only; existing version rows stay immutable.
    op.create_unique_constraint(
        "uq_hypothesis_versions_scope", "hypothesis_versions", ["id", "workspace_id", "campaign_id"]
    )
    op.create_table(
        "hypothesis_heads",
        identifier("hypothesis_id", "marketing_hypotheses.id", primary=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("latest_version_id", sa.Uuid(), sa.ForeignKey("hypothesis_versions.id")),
        sa.Column("approved_version_id", sa.Uuid(), sa.ForeignKey("hypothesis_versions.id")),
        sa.CheckConstraint(
            "status IN ('DRAFT','ACTIVE','PAUSED','CLOSED','ARCHIVED')", name="hypothesis_status"
        ),
        sa.CheckConstraint("revision >= 0", name="head_revision"),
        sa.CheckConstraint(
            "status <> 'ACTIVE' OR approved_version_id IS NOT NULL", name="active_approved"
        ),
    )
    op.create_table(
        "hypothesis_events",
        identifier("id", primary=True),
        identifier("hypothesis_id", "marketing_hypotheses.id"),
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("hypothesis_versions.id")),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        identifier("actor_id", "users.id"),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        timestamp(),
        sa.UniqueConstraint("hypothesis_id", "revision"),
        sa.CheckConstraint("revision > 0", name="event_revision"),
        sa.CheckConstraint(
            "event_type IN ('CREATED','VERSION_CREATED','SUBMITTED','APPROVED','REJECTED',"
            "'ACTIVATED','PAUSED','CLOSED','ARCHIVED','DECISION_RECORDED','EXPERIMENT_LINKED')",
            name="hypothesis_event",
        ),
    )
    op.create_table(
        "hypothesis_analysis_sources",
        identifier("version_id", "hypothesis_versions.id", primary=True),
        identifier("analysis_id", "marketing_feedback_analyses.id", primary=True),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("snapshot_hash", sa.String(), nullable=False),
        identifier("linked_by", "users.id"),
        timestamp(),
    )
    op.create_table(
        "hypothesis_experiments",
        identifier("experiment_id", "marketing_experiments.id", primary=True),
        identifier("version_id", "hypothesis_versions.id"),
        identifier("approval_event_id", "hypothesis_events.id"),
        identifier("linked_by", "users.id"),
        timestamp(),
        sa.UniqueConstraint("version_id", "experiment_id"),
    )
    op.create_table(
        "hypothesis_decisions",
        identifier("id", primary=True),
        identifier("version_id"),
        identifier("workspace_id", "workspaces.id"),
        identifier("campaign_id", "campaigns.id"),
        identifier("event_id", "hypothesis_events.id"),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("criterion", sa.Text(), nullable=False),
        sa.Column("evidence_summary", sa.Text(), nullable=False),
        sa.Column("limitations", JSONB(), nullable=False),
        sa.Column("experiment_results", JSONB(), nullable=False),
        identifier("recorded_by", "users.id"),
        timestamp(),
        sa.UniqueConstraint("id", "version_id"),
        sa.UniqueConstraint("event_id"),
        sa.ForeignKeyConstraint(
            ["version_id", "workspace_id", "campaign_id"],
            [
                "hypothesis_versions.id",
                "hypothesis_versions.workspace_id",
                "hypothesis_versions.campaign_id",
            ],
        ),
        sa.CheckConstraint(
            "result IN ('SUPPORTED','NOT_SUPPORTED','INCONCLUSIVE','SUPERSEDED')",
            name="hypothesis_result",
        ),
        sa.CheckConstraint(
            "criterion ~ '\\S' AND evidence_summary ~ '\\S' "
            "AND jsonb_typeof(limitations) = 'array'",
            name="decision_evidence",
        ),
    )
    for suffix, target, field in (
        ("experiments", "hypothesis_experiments", "experiment_id"),
        ("analyses", "hypothesis_analysis_sources", "analysis_id"),
    ):
        op.create_table(
            f"hypothesis_decision_{suffix}",
            identifier("decision_id", primary=True),
            identifier(field, primary=True),
            identifier("version_id"),
            sa.ForeignKeyConstraint(
                ["decision_id", "version_id"],
                ["hypothesis_decisions.id", "hypothesis_decisions.version_id"],
            ),
            sa.ForeignKeyConstraint(
                ["version_id", field], [f"{target}.version_id", f"{target}.{field}"]
            ),
        )
    # Serialize every command on the immutable root, including the first command
    # on a legacy identity which has no head projection yet.
    op.execute("""
        CREATE FUNCTION validate_hypothesis_event() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE current_revision integer;
        BEGIN
            PERFORM 1 FROM marketing_hypotheses WHERE id=NEW.hypothesis_id FOR UPDATE;
            IF NEW.version_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM hypothesis_versions
                WHERE id=NEW.version_id AND hypothesis_id=NEW.hypothesis_id
            ) THEN
                RAISE EXCEPTION 'Hypothesis event subject mismatch' USING ERRCODE='23514';
            END IF;
            SELECT revision INTO current_revision FROM hypothesis_heads
            WHERE hypothesis_id=NEW.hypothesis_id;
            IF NEW.revision <> coalesce(current_revision,0)+1 THEN
                RAISE EXCEPTION 'Stale hypothesis event revision' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER validate_hypothesis_event BEFORE INSERT ON hypothesis_events "
        "FOR EACH ROW EXECUTE FUNCTION validate_hypothesis_event()"
    )
    op.execute("""
        CREATE FUNCTION validate_hypothesis_head() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Hypothesis head history cannot be deleted' USING ERRCODE='23514';
            END IF;
            IF TG_OP='UPDATE' AND (
                NEW.hypothesis_id<>OLD.hypothesis_id OR NEW.revision<>OLD.revision+1
            ) THEN
                RAISE EXCEPTION 'Invalid hypothesis projection revision' USING ERRCODE='23514';
            END IF;
            IF NEW.latest_version_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM hypothesis_versions
                WHERE id=NEW.latest_version_id AND hypothesis_id=NEW.hypothesis_id
            ) THEN RAISE EXCEPTION 'Hypothesis head subject mismatch' USING ERRCODE='23514'; END IF;
            IF NEW.revision>0 AND NOT EXISTS (
                SELECT 1 FROM hypothesis_events
                WHERE hypothesis_id=NEW.hypothesis_id AND revision=NEW.revision
            ) THEN
                RAISE EXCEPTION 'Hypothesis projection requires an event' USING ERRCODE='23514';
            END IF;
            IF NEW.approved_version_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM hypothesis_events WHERE hypothesis_id=NEW.hypothesis_id
                AND version_id=NEW.approved_version_id AND event_type='APPROVED'
            ) THEN
                RAISE EXCEPTION 'Hypothesis head requires exact approval' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER validate_hypothesis_head BEFORE INSERT OR UPDATE OR DELETE "
        "ON hypothesis_heads FOR EACH ROW EXECUTE FUNCTION validate_hypothesis_head()"
    )
    op.execute("""
        CREATE FUNCTION freeze_hypothesis_analysis_source() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE source marketing_feedback_analyses; subject_campaign uuid;
        BEGIN
            SELECT campaign_id INTO subject_campaign FROM hypothesis_versions
            WHERE id=NEW.version_id;
            SELECT * INTO source FROM marketing_feedback_analyses
            WHERE id=NEW.analysis_id FOR SHARE;
            IF NOT FOUND OR source.campaign_id<>subject_campaign
               OR source.generated_at IS NULL OR source.status='FAILED' THEN
                RAISE EXCEPTION 'Hypothesis analysis source is unavailable or outside campaign'
                USING ERRCODE='23514';
            END IF;
            NEW.snapshot := to_jsonb(source);
            NEW.snapshot_hash := encode(sha256(convert_to(NEW.snapshot::text,'UTF8')),'hex');
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER freeze_hypothesis_analysis_source BEFORE INSERT "
        "ON hypothesis_analysis_sources "
        "FOR EACH ROW EXECUTE FUNCTION freeze_hypothesis_analysis_source()"
    )
    op.execute("""
        CREATE FUNCTION validate_hypothesis_experiment() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE subject hypothesis_versions; head hypothesis_heads;
        BEGIN
            SELECT * INTO subject FROM hypothesis_versions WHERE id=NEW.version_id;
            PERFORM 1 FROM marketing_hypotheses WHERE id=subject.hypothesis_id FOR UPDATE;
            SELECT * INTO head FROM hypothesis_heads WHERE hypothesis_id=subject.hypothesis_id;
            IF head.status IS DISTINCT FROM 'ACTIVE'
               OR head.approved_version_id IS DISTINCT FROM NEW.version_id OR NOT EXISTS (
                SELECT 1 FROM hypothesis_events WHERE id=NEW.approval_event_id
                AND version_id=NEW.version_id AND event_type='APPROVED'
            ) OR NOT EXISTS (
                SELECT 1 FROM marketing_experiments WHERE id=NEW.experiment_id
                AND campaign_id=subject.campaign_id AND status='DRAFT'
            ) THEN
                RAISE EXCEPTION 'Experiment requires exact active approved hypothesis'
                USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER validate_hypothesis_experiment BEFORE INSERT ON hypothesis_experiments "
        "FOR EACH ROW EXECUTE FUNCTION validate_hypothesis_experiment()"
    )
    op.execute("""
        CREATE FUNCTION validate_hypothesis_decision() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE evidence_id text; evidence marketing_experiments; frozen jsonb := '{}'::jsonb;
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM hypothesis_versions WHERE id=NEW.version_id
                AND snapshot->>'verification_criterion'=NEW.criterion
            ) THEN
                RAISE EXCEPTION 'Decision criterion must match the immutable hypothesis version'
                USING ERRCODE='23514';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM hypothesis_events WHERE id=NEW.event_id
                AND version_id=NEW.version_id AND event_type='DECISION_RECORDED'
                AND actor_id=NEW.recorded_by
            ) OR NOT EXISTS (
                SELECT 1 FROM hypothesis_events
                WHERE version_id=NEW.version_id AND event_type='APPROVED'
            ) THEN
                RAISE EXCEPTION 'Decision requires exact approved subject and audit event'
                USING ERRCODE='23514';
            END IF;
            IF jsonb_typeof(NEW.experiment_results) IS DISTINCT FROM 'object' THEN
                RAISE EXCEPTION 'Invalid decision evidence object' USING ERRCODE='23514';
            END IF;
            FOR evidence_id IN SELECT jsonb_object_keys(NEW.experiment_results) LOOP
                SELECT e.* INTO evidence FROM marketing_experiments e
                JOIN hypothesis_experiments h ON h.experiment_id=e.id
                WHERE e.id::text=evidence_id AND h.version_id=NEW.version_id
                AND e.status='COMPLETED' FOR SHARE OF e;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Decision requires exact completed experiment evidence'
                    USING ERRCODE='23514';
                END IF;
                frozen := frozen || jsonb_build_object(evidence_id, jsonb_build_object(
                    'status', evidence.status, 'result_summary', evidence.result_summary,
                    'limitations', evidence.limitations, 'result_data', evidence.result_data,
                    'success_metric', evidence.success_metric
                ));
            END LOOP;
            IF NEW.result IN ('SUPPORTED','NOT_SUPPORTED') AND frozen='{}'::jsonb THEN
                RAISE EXCEPTION 'Supported or unsupported decision needs completed evidence'
                USING ERRCODE='23514';
            END IF;
            IF NEW.result='INCONCLUSIVE' AND jsonb_array_length(NEW.limitations)=0 THEN
                RAISE EXCEPTION 'Inconclusive decision requires explicit limitations'
                USING ERRCODE='23514';
            END IF;
            NEW.experiment_results := frozen;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER validate_hypothesis_decision BEFORE INSERT ON hypothesis_decisions "
        "FOR EACH ROW EXECUTE FUNCTION validate_hypothesis_decision()"
    )
    op.execute("""
        CREATE FUNCTION verify_hypothesis_decision_links() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE subject_id uuid; frozen_ids text[]; linked_ids text[];
        BEGIN
            IF TG_TABLE_NAME='hypothesis_decisions' THEN subject_id := NEW.id;
            ELSE subject_id := NEW.decision_id; END IF;
            SELECT ARRAY(SELECT jsonb_object_keys(experiment_results) AS key ORDER BY key)
            INTO frozen_ids FROM hypothesis_decisions WHERE id=subject_id;
            SELECT ARRAY(SELECT experiment_id::text FROM hypothesis_decision_experiments
                WHERE decision_id=subject_id ORDER BY experiment_id::text) INTO linked_ids;
            IF frozen_ids IS DISTINCT FROM linked_ids THEN
                RAISE EXCEPTION 'Frozen decision evidence must match typed experiment links'
                USING ERRCODE='23514';
            END IF;
            RETURN NULL;
        END $$
    """)
    for table in ("hypothesis_decisions", "hypothesis_decision_experiments"):
        op.execute(
            f"CREATE CONSTRAINT TRIGGER verify_hypothesis_decision_links AFTER INSERT ON {table} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
            "EXECUTE FUNCTION verify_hypothesis_decision_links()"
        )
    for table in RECORDS:
        op.execute(
            f"CREATE TRIGGER reject_hypothesis_mutation BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_hypothesis_mutation()"
        )


def downgrade() -> None:
    bind = op.get_bind()
    tables = ", ".join(("hypothesis_heads", *RECORDS))
    bind.execute(sa.text(f"LOCK TABLE {tables} IN ACCESS EXCLUSIVE MODE"))
    for table in ("hypothesis_heads", *RECORDS):
        if bind.scalar(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")):
            raise RuntimeError("Refusing to drop recorded hypothesis lifecycle history")
    for table in reversed(RECORDS):
        op.drop_table(table)
    op.drop_table("hypothesis_heads")
    op.drop_constraint("uq_hypothesis_versions_scope", "hypothesis_versions", type_="unique")
    for function in (
        "validate_hypothesis_event",
        "validate_hypothesis_head",
        "freeze_hypothesis_analysis_source",
        "validate_hypothesis_experiment",
        "validate_hypothesis_decision",
        "verify_hypothesis_decision_links",
    ):
        op.execute(f"DROP FUNCTION {function}()")
