"""Bounded Website Content Manager preparation and typed source bridge."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "20261203_0046"
down_revision = "20261203_0045"
branch_labels = None
depends_on = None

TABLES = (
    "website_site_snapshots",
    "website_model_budgets",
    "website_preparations",
    "website_model_requests",
    "website_source_bridges",
)


def reference(name, target, *, nullable=False, primary_key=False, unique=False):
    return sa.Column(
        name,
        pg.UUID(),
        sa.ForeignKey(target, ondelete="RESTRICT"),
        nullable=nullable,
        primary_key=primary_key,
        unique=unique,
    )


def stamp(name="created_at", *, nullable=False, default=True):
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default else None,
    )


def digest(name, *, nullable=False):
    return sa.Column(name, sa.String(64), nullable=nullable)


def upgrade():
    op.execute("ALTER TYPE task_type ADD VALUE IF NOT EXISTS 'PREPARE_WEBSITE_CONTENT'")
    op.add_column(
        "studio_wordpress_operations", sa.Column("remote_media", pg.JSONB(), nullable=True)
    )
    op.create_table(
        TABLES[0],
        sa.Column("id", pg.UUID(), primary_key=True),
        reference("campaign_id", "campaigns.id"),
        sa.Column("server_target_id", sa.String(200), nullable=False),
        sa.Column("origin", sa.String(512), nullable=False),
        sa.Column("snapshot", pg.JSONB(), nullable=False),
        digest("snapshot_hash"),
        reference("created_by", "users.id"),
        stamp(),
    )
    op.create_table(
        TABLES[1],
        sa.Column("id", pg.UUID(), primary_key=True),
        reference("task_id", "tasks.id", unique=True),
        reference("campaign_id", "campaigns.id"),
        reference("agent_id", "agents.id"),
        digest("input_digest"),
        sa.Column("model", sa.String(255)),
        sa.Column("limits", pg.JSONB(), nullable=False),
        *[
            sa.Column(name, sa.Integer(), nullable=False, server_default="0")
            for name in ("model_request_limit", "model_requests_used", "tool_calls_used")
        ],
        reference("authorized_by", "users.id", nullable=True),
        stamp("authorized_at", nullable=True, default=False),
        stamp("revoked_at", nullable=True, default=False),
        stamp(),
        sa.CheckConstraint("model_request_limit BETWEEN 0 AND 2", name="request_limit"),
        sa.CheckConstraint(
            "model_requests_used BETWEEN 0 AND model_request_limit", name="requests_used"
        ),
        sa.CheckConstraint("tool_calls_used >= 0", name="tools_used"),
    )
    op.create_table(
        TABLES[2],
        sa.Column("id", pg.UUID(), primary_key=True),
        reference("campaign_id", "campaigns.id"),
        reference("task_id", "tasks.id", unique=True),
        reference("root_budget_id", "website_model_budgets.id", unique=True),
        reference("source_content_version_id", "content_versions.id"),
        reference("source_approval_id", "approvals.id"),
        reference("site_snapshot_id", "website_site_snapshots.id"),
        reference("parent_preparation_id", "website_preparations.id", nullable=True),
        reference("requested_by", "users.id"),
        sa.Column("command_id", pg.UUID(), nullable=False),
        sa.Column("input_snapshot", pg.JSONB(), nullable=False),
        digest("input_digest"),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("result", pg.JSONB()),
        digest("preparation_hash", nullable=True),
        reference("studio_version_id", "content_asset_versions.id", nullable=True),
        digest("studio_snapshot_hash", nullable=True),
        reference("writer_revision_task_id", "tasks.id", nullable=True),
        reference("approved_by", "users.id", nullable=True),
        stamp("approved_at", nullable=True, default=False),
        stamp(),
        sa.UniqueConstraint("campaign_id", "requested_by", "command_id"),
    )
    op.create_table(
        TABLES[3],
        sa.Column("id", pg.UUID(), primary_key=True),
        reference("root_budget_id", "website_model_budgets.id"),
        reference("agent_run_id", "agent_runs.id"),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        digest("input_digest"),
        sa.Column("model", sa.String(255), nullable=False),
        sa.Column("input_token_bound", sa.Integer(), nullable=False),
        sa.Column("max_output_tokens", sa.Integer(), nullable=False),
        stamp("reserved_at"),
        sa.UniqueConstraint("root_budget_id", "ordinal"),
    )
    op.create_table(
        TABLES[4],
        reference("preparation_id", "website_preparations.id", primary_key=True),
        reference("source_content_version_id", "content_versions.id"),
        reference("source_approval_id", "approvals.id"),
        digest("source_snapshot_hash"),
        reference("studio_version_id", "content_asset_versions.id", unique=True),
        digest("studio_snapshot_hash"),
        digest("preparation_hash"),
        reference("agent_run_id", "agent_runs.id", nullable=True),
        reference("actor_id", "users.id"),
        stamp(),
    )
    op.execute("""
        CREATE FUNCTION immutable_website_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'Website evidence is immutable' USING ERRCODE='23514'; END $$
    """)
    for table in (TABLES[0], TABLES[3], TABLES[4]):
        op.execute(
            f"CREATE TRIGGER immutable_website_evidence BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION immutable_website_evidence()"
        )
    op.execute("""
        CREATE FUNCTION protect_website_budget() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Website budget history cannot be deleted' USING ERRCODE='23514';
            END IF;
            IF (NEW.id,NEW.task_id,NEW.campaign_id,NEW.agent_id,NEW.input_digest,NEW.model)
                IS DISTINCT FROM (OLD.id,OLD.task_id,OLD.campaign_id,OLD.agent_id,
                    OLD.input_digest,OLD.model)
                OR NEW.model_requests_used<OLD.model_requests_used
                OR NEW.tool_calls_used<OLD.tool_calls_used
                OR NEW.model_request_limit NOT BETWEEN 0 AND 2
                OR NEW.model_requests_used>NEW.model_request_limit
                OR NEW.tool_calls_used>coalesce((NEW.limits->>'max_tool_calls')::integer,0)
                OR (OLD.authorized_at IS NOT NULL AND
                    (NEW.authorized_by,NEW.authorized_at,NEW.model_request_limit,NEW.limits)
                    IS DISTINCT FROM (OLD.authorized_by,OLD.authorized_at,
                        OLD.model_request_limit,OLD.limits))
                OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at)
                THEN RAISE EXCEPTION 'Website authorization cannot expand or reset'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER protect_website_budget BEFORE UPDATE OR DELETE ON website_model_budgets "
        "FOR EACH ROW EXECUTE FUNCTION protect_website_budget()"
    )
    op.execute("""
        CREATE FUNCTION protect_website_preparation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Website preparation history cannot be deleted'
                    USING ERRCODE='23514';
            END IF;
            IF (NEW.id,NEW.campaign_id,NEW.task_id,NEW.root_budget_id,NEW.source_content_version_id,
                NEW.source_approval_id,NEW.site_snapshot_id,NEW.parent_preparation_id,NEW.requested_by,
                NEW.command_id,NEW.input_snapshot,NEW.input_digest,NEW.created_at) IS DISTINCT FROM
                (OLD.id,OLD.campaign_id,OLD.task_id,OLD.root_budget_id,OLD.source_content_version_id,
                OLD.source_approval_id,OLD.site_snapshot_id,OLD.parent_preparation_id,OLD.requested_by,
                OLD.command_id,OLD.input_snapshot,OLD.input_digest,OLD.created_at)
                OR (OLD.result IS NOT NULL AND (NEW.result,NEW.preparation_hash) IS DISTINCT FROM
                    (OLD.result,OLD.preparation_hash))
                OR (OLD.studio_version_id IS NOT NULL
                    AND (NEW.studio_version_id,NEW.studio_snapshot_hash)
                    IS DISTINCT FROM (OLD.studio_version_id,OLD.studio_snapshot_hash))
                OR (OLD.writer_revision_task_id IS NOT NULL
                    AND NEW.writer_revision_task_id IS DISTINCT FROM OLD.writer_revision_task_id)
                OR (OLD.approved_at IS NOT NULL AND (NEW.approved_at,NEW.approved_by)
                    IS DISTINCT FROM (OLD.approved_at,OLD.approved_by)) THEN
                RAISE EXCEPTION 'Website frozen source/result is immutable' USING ERRCODE='23514';
            END IF;
            IF NEW.approved_at IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM website_source_bridges b JOIN content_asset_approvals a
                    ON a.version_id=b.studio_version_id AND a.snapshot_hash=b.studio_snapshot_hash
                WHERE b.preparation_id=NEW.id AND b.preparation_hash=NEW.preparation_hash
                    AND NEW.studio_version_id=b.studio_version_id) THEN
                RAISE EXCEPTION 'Website approval needs its exact Studio bridge'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER protect_website_preparation BEFORE UPDATE OR DELETE "
        "ON website_preparations "
        "FOR EACH ROW EXECUTE FUNCTION protect_website_preparation()"
    )
    op.execute("""
        CREATE FUNCTION validate_website_request() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE b website_model_budgets%ROWTYPE;
        BEGIN
            SELECT * INTO b FROM website_model_budgets
                WHERE id=NEW.root_budget_id FOR UPDATE;
            IF NOT FOUND OR b.authorized_at IS NULL OR b.authorized_by IS NULL
                OR b.revoked_at IS NOT NULL OR NEW.ordinal<=0
                OR NEW.ordinal<>b.model_requests_used OR NEW.ordinal>b.model_request_limit
                OR NEW.input_digest<>b.input_digest OR NEW.model<>b.model
                OR NEW.input_token_bound<>(b.limits->>'max_input_tokens')::integer
                OR NEW.max_output_tokens<>(b.limits->>'max_output_tokens')::integer
                OR NOT EXISTS (SELECT 1 FROM agent_runs r JOIN tasks t ON t.id=r.task_id
                    WHERE r.id=NEW.agent_run_id AND r.task_id=b.task_id
                    AND r.agent_id=b.agent_id AND r.model=b.model AND r.status='RUNNING'
                    AND t.status='IN_PROGRESS' AND t.task_type::text='PREPARE_WEBSITE_CONTENT'
                    AND r.input_data->>'wcm_root_budget_id'=b.id::text) THEN
                RAISE EXCEPTION 'Website request needs its exact active bounded consent'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER validate_website_request BEFORE INSERT ON website_model_requests "
        "FOR EACH ROW EXECUTE FUNCTION validate_website_request()"
    )
    op.execute("""
        CREATE FUNCTION validate_website_bridge() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE p website_preparations%ROWTYPE;
        BEGIN
            SELECT * INTO p FROM website_preparations
                WHERE id=NEW.preparation_id FOR UPDATE;
            IF NOT FOUND OR p.result IS NULL OR p.studio_version_id IS NULL
                OR NEW.source_content_version_id<>p.source_content_version_id
                OR NEW.source_approval_id<>p.source_approval_id
                OR NEW.source_snapshot_hash<>
                    p.input_snapshot->'source'->'source_ref'->>'source_snapshot_hash'
                OR NEW.studio_version_id<>p.studio_version_id
                OR NEW.studio_snapshot_hash<>p.studio_snapshot_hash
                OR NEW.preparation_hash<>p.preparation_hash OR NEW.actor_id<>p.requested_by
                OR NOT EXISTS (SELECT 1 FROM content_asset_versions v
                    WHERE v.id=NEW.studio_version_id AND v.campaign_id=p.campaign_id
                    AND v.snapshot_hash=NEW.studio_snapshot_hash
                    AND v.payload=p.result->'article_proposal')
                OR (NEW.agent_run_id IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM agent_runs r WHERE r.id=NEW.agent_run_id
                    AND r.task_id=p.task_id AND r.campaign_id=p.campaign_id)) THEN
                RAISE EXCEPTION 'Website bridge needs its exact core and Studio snapshots'
                    USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(
        "CREATE TRIGGER validate_website_bridge BEFORE INSERT ON website_source_bridges "
        "FOR EACH ROW EXECUTE FUNCTION validate_website_bridge()"
    )


def downgrade():
    op.execute(
        "LOCK TABLE website_site_snapshots,website_model_budgets,website_preparations,"
        "website_model_requests,website_source_bridges,tasks,agents,"
        "studio_wordpress_operations IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""DO $$ BEGIN
        IF EXISTS(SELECT 1 FROM website_site_snapshots)
            OR EXISTS(SELECT 1 FROM website_model_budgets)
            OR EXISTS(SELECT 1 FROM website_preparations)
            OR EXISTS(SELECT 1 FROM website_model_requests)
            OR EXISTS(SELECT 1 FROM website_source_bridges)
            OR EXISTS(SELECT 1 FROM studio_wordpress_operations WHERE remote_media IS NOT NULL)
            OR EXISTS(SELECT 1 FROM agents WHERE slug='website_content_manager'
                OR role='website_content_manager')
            OR EXISTS(SELECT 1 FROM tasks WHERE task_type::text='PREPARE_WEBSITE_CONTENT') THEN
            RAISE EXCEPTION 'Cannot downgrade: Website Content Manager history exists';
        END IF; END $$""")
    for table in reversed(TABLES):
        op.drop_table(table)
    op.drop_column("studio_wordpress_operations", "remote_media")
    for name in (
        "protect_website_preparation",
        "protect_website_budget",
        "immutable_website_evidence",
        "validate_website_request",
        "validate_website_bridge",
    ):
        op.execute(f"DROP FUNCTION {name}()")
    op.execute("ALTER TABLE tasks ALTER COLUMN task_type TYPE varchar USING task_type::text")
    op.execute("DROP TYPE task_type")
    op.execute(
        "CREATE TYPE task_type AS ENUM ('CAMPAIGN_PLANNING','KNOWLEDGE_RESEARCH','WRITE_ARTICLE',"
        "'CREATE_SOCIAL_POSTS','CONTENT_REVISION','ANALYZE_PERFORMANCE','MANUAL')"
    )
    op.execute("ALTER TABLE tasks ALTER COLUMN task_type TYPE task_type USING task_type::task_type")
