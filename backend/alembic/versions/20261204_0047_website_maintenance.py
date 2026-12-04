"""Immutable public observations and scoped revision proposals using the existing WP queue."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "20261204_0047"
down_revision = "20261203_0046"
branch_labels = None
depends_on = None


# Exact 0041 definition retained for an empty, guarded downgrade. Never edit 0041.
LEGACY_REVISION_GUARD_SQL = """
        CREATE FUNCTION protect_wordpress_revision_evidence() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'WordPress revision evidence is immutable';
            END IF;
            IF TG_OP = 'INSERT' THEN
                IF NEW.status <> 'queued' THEN
                    RAISE EXCEPTION 'WordPress revision must start queued';
                END IF;
                RETURN NEW;
            END IF;
            IF (NEW.id, NEW.delivery_id, NEW.expected_revision_id, NEW.article_version_id,
                NEW.mode, NEW.requested_by, NEW.requested_at) IS DISTINCT FROM
               (OLD.id, OLD.delivery_id, OLD.expected_revision_id, OLD.article_version_id,
                OLD.mode, OLD.requested_by, OLD.requested_at)
            THEN
                RAISE EXCEPTION 'WordPress revision intent is immutable';
            END IF;

            IF OLD.phase = 'image' AND OLD.status IN ('running','unknown')
                AND OLD.lease_id IS NOT NULL
                AND NEW.phase = 'replace' AND NEW.status = 'queued'
                AND NEW.media_id IS NOT NULL AND NEW.media_slug IS NOT NULL
                AND NEW.started_at IS NULL AND NEW.finished_at IS NULL
                AND NEW.lease_id IS NULL AND NEW.failure_code IS NULL
                AND NEW.reconcile_requested_by IS NULL AND NEW.reconcile_requested_at IS NULL
                AND NEW.reconcile_started_at IS NULL AND NEW.reconcile_finished_at IS NULL
                AND NEW.reconciliation_failure_code IS NULL
            THEN
                RETURN NEW;
            END IF;

            IF (NEW.phase, NEW.media_id, NEW.media_slug) IS DISTINCT FROM
               (OLD.phase, OLD.media_id, OLD.media_slug)
                OR NOT (
                    (OLD.status = 'queued' AND NEW.status = 'running') OR
                    (OLD.status = 'running' AND NEW.status IN ('unknown','failed','succeeded')) OR
                    (OLD.status = 'unknown' AND NEW.status IN ('unknown','succeeded'))
                )
            THEN
                RAISE EXCEPTION 'Invalid change to WordPress revision evidence';
            END IF;
            RETURN NEW;
        END;
        $$
        """

TYPED_REVISION_ALLOWANCES_SQL = """
            -- Typed audit may retain late/cancelled/expired/lost-lease evidence,
            -- but can change no execution field or authority. The separate
            -- append-only evidence trigger still validates the complete prefix.
            IF OLD.website_proposal_id IS NOT NULL
                AND NEW.website_proposal_id IS NOT DISTINCT FROM OLD.website_proposal_id
                AND (to_jsonb(NEW) - 'website_result_evidence')
                    IS NOT DISTINCT FROM (to_jsonb(OLD) - 'website_result_evidence')
                AND NEW.remote_media IS NOT DISTINCT FROM OLD.remote_media
                AND NEW.website_result_evidence IS DISTINCT FROM OLD.website_result_evidence
                AND jsonb_typeof(NEW.website_result_evidence) = 'array'
                AND (CASE WHEN jsonb_typeof(NEW.website_result_evidence) = 'array'
                    THEN jsonb_array_length(NEW.website_result_evidence) ELSE -1 END)
                    > (CASE WHEN OLD.website_result_evidence IS NULL THEN 0
                        WHEN jsonb_typeof(OLD.website_result_evidence) = 'array'
                        THEN jsonb_array_length(OLD.website_result_evidence) ELSE 2147483647 END)
                AND EXISTS (
                SELECT 1 FROM website_revision_proposals p
                JOIN studio_wordpress_deliveries d ON d.id = OLD.delivery_id
                WHERE p.id = OLD.website_proposal_id
                  AND p.execution_revision_id = OLD.id
                  AND p.placement_id = OLD.delivery_id
                  AND p.campaign_id = d.campaign_id
                  AND p.candidate_version_id = OLD.article_version_id
                  AND p.mode = OLD.mode
                  AND (p.snapshot #>> '{scope,current_revision_id}')
                      IS NOT DISTINCT FROM OLD.expected_revision_id::text
                )
            THEN
                RETURN NEW;
            END IF;

            -- A queued typed execution can be revoked only by its confirmed,
            -- persisted proposal cancellation. No other row field may change.
            IF OLD.website_proposal_id IS NOT NULL
                AND NEW.website_proposal_id IS NOT DISTINCT FROM OLD.website_proposal_id
                AND OLD.status = 'queued' AND NEW.status = 'failed'
                AND OLD.lease_id IS NULL AND NEW.lease_id IS NULL
                AND OLD.started_at IS NULL AND OLD.finished_at IS NULL
                AND OLD.failure_code IS NULL
                AND NEW.started_at IS NOT NULL AND NEW.finished_at = NEW.started_at
                AND NEW.started_at >= OLD.requested_at
                AND NEW.failure_code = 'WCM_PROPOSAL_CANCELLED'
                AND NEW.remote_media IS NOT DISTINCT FROM OLD.remote_media
                AND NEW.website_result_evidence IS NOT DISTINCT FROM OLD.website_result_evidence
                AND (to_jsonb(NEW) - ARRAY['status','started_at','finished_at','failure_code'])
                    IS NOT DISTINCT FROM
                    (to_jsonb(OLD) - ARRAY['status','started_at','finished_at','failure_code'])
                AND EXISTS (
                SELECT 1 FROM website_revision_proposals p
                JOIN studio_wordpress_deliveries d ON d.id = OLD.delivery_id
                WHERE p.id = OLD.website_proposal_id
                  AND p.execution_revision_id = OLD.id
                  AND p.placement_id = OLD.delivery_id
                  AND p.campaign_id = d.campaign_id
                  AND p.candidate_version_id = OLD.article_version_id
                  AND p.mode = OLD.mode
                  AND (p.snapshot #>> '{scope,current_revision_id}')
                      IS NOT DISTINCT FROM OLD.expected_revision_id::text
                  AND p.cancelled_at IS NOT NULL AND p.cancelled_by IS NOT NULL
                  AND NEW.started_at >= p.cancelled_at
                )
            THEN
                RETURN NEW;
            END IF;
"""


def typed_revision_guard_sql():
    marker = "            IF OLD.phase = 'image' AND OLD.status IN ('running','unknown')"
    assert LEGACY_REVISION_GUARD_SQL.count(marker) == 1
    return LEGACY_REVISION_GUARD_SQL.replace(
        "CREATE FUNCTION protect_wordpress_revision_evidence()",
        "CREATE OR REPLACE FUNCTION protect_wordpress_revision_evidence()",
        1,
    ).replace(marker, TYPED_REVISION_ALLOWANCES_SQL + marker, 1)


def ref(name, table, *, nullable=False, unique=False):
    return sa.Column(
        name, pg.UUID(), sa.ForeignKey(table, ondelete="RESTRICT"), nullable=nullable, unique=unique
    )


def upgrade():
    op.create_table(
        "website_observations",
        sa.Column("id", pg.UUID(), primary_key=True),
        ref("campaign_id", "campaigns.id"),
        ref("placement_id", "studio_wordpress_deliveries.id"),
        ref("requested_by", "users.id"),
        sa.Column("command_id", pg.UUID(), nullable=False),
        sa.Column("snapshot", pg.JSONB(), nullable=False),
        sa.Column("observation_hash", sa.String(64), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("campaign_id", "requested_by", "command_id"),
        sa.CheckConstraint("observation_hash ~ '^[0-9a-f]{64}$'", name="observation_digest"),
    )
    op.create_table(
        "website_revision_proposals",
        sa.Column("id", pg.UUID(), primary_key=True),
        ref("campaign_id", "campaigns.id"),
        ref("placement_id", "studio_wordpress_deliveries.id"),
        ref("observation_id", "website_observations.id"),
        ref("source_content_item_id", "content_items.id"),
        ref("current_version_id", "content_asset_versions.id"),
        ref("candidate_version_id", "content_asset_versions.id"),
        ref("requested_by", "users.id"),
        sa.Column("command_id", pg.UUID(), nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("snapshot", pg.JSONB(), nullable=False),
        sa.Column("diff", pg.JSONB(), nullable=False),
        sa.Column("proposal_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        ref("approved_by", "users.id", nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("approval_snapshot", pg.JSONB()),
        ref("cancelled_by", "users.id", nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)),
        ref("execution_revision_id", "studio_wordpress_revisions.id", nullable=True, unique=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("campaign_id", "requested_by", "command_id"),
        sa.CheckConstraint("mode IN ('update','restore')", name="maintenance_mode"),
        sa.CheckConstraint("proposal_hash ~ '^[0-9a-f]{64}$'", name="proposal_digest"),
        sa.CheckConstraint(
            "(approved_by IS NULL) = (approved_at IS NULL)", name="proposal_approval_pair"
        ),
        sa.CheckConstraint(
            "(approved_at IS NULL) = (approval_snapshot IS NULL)",
            name="proposal_approval_snapshot_pair",
        ),
        sa.CheckConstraint(
            "(cancelled_by IS NULL) = (cancelled_at IS NULL)", name="proposal_cancel_pair"
        ),
        sa.CheckConstraint(
            "execution_revision_id IS NULL OR approved_at IS NOT NULL",
            name="proposal_execution_approval",
        ),
    )
    op.add_column(
        "studio_wordpress_revisions",
        ref("website_proposal_id", "website_revision_proposals.id", nullable=True, unique=True),
    )
    op.add_column("studio_wordpress_revisions", sa.Column("remote_media", pg.JSONB()))
    op.add_column("studio_wordpress_revisions", sa.Column("website_result_evidence", pg.JSONB()))
    op.execute("""
    CREATE FUNCTION guard_website_maintenance_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'DELETE' OR TG_TABLE_NAME = 'website_observations' THEN
        RAISE EXCEPTION 'Website maintenance observations/history are immutable';
      END IF;
      IF (to_jsonb(NEW) - ARRAY['approved_by','approved_at','approval_snapshot',
                               'cancelled_by','cancelled_at',
                               'execution_revision_id'])
         IS DISTINCT FROM
         (to_jsonb(OLD) - ARRAY['approved_by','approved_at','approval_snapshot',
                               'cancelled_by','cancelled_at',
                               'execution_revision_id']) THEN
        RAISE EXCEPTION 'Website proposal input is immutable';
      END IF;
      IF OLD.approved_at IS NOT NULL AND
         (NEW.approved_by,NEW.approved_at,NEW.approval_snapshot)
         IS DISTINCT FROM (OLD.approved_by,OLD.approved_at,OLD.approval_snapshot) THEN
        RAISE EXCEPTION 'Website proposal approval is immutable';
      END IF;
      IF OLD.cancelled_at IS NOT NULL AND
         (NEW.cancelled_by,NEW.cancelled_at)
         IS DISTINCT FROM (OLD.cancelled_by,OLD.cancelled_at) THEN
        RAISE EXCEPTION 'Website proposal cancellation is immutable';
      END IF;
      IF OLD.execution_revision_id IS NOT NULL AND
         NEW.execution_revision_id IS DISTINCT FROM OLD.execution_revision_id THEN
        RAISE EXCEPTION 'Website proposal execution is immutable';
      END IF;
      IF OLD.cancelled_at IS NOT NULL AND
         (NEW.approved_at IS DISTINCT FROM OLD.approved_at OR
          NEW.execution_revision_id IS DISTINCT FROM OLD.execution_revision_id) THEN
        RAISE EXCEPTION 'Cancelled website proposal cannot be approved or executed';
      END IF;
      RETURN NEW;
    END $$;
    """)
    op.execute("""
    CREATE TRIGGER website_observation_immutable BEFORE UPDATE OR DELETE ON website_observations
      FOR EACH ROW EXECUTE FUNCTION guard_website_maintenance_history();
    """)
    op.execute("""
    CREATE TRIGGER website_proposal_immutable BEFORE UPDATE OR DELETE ON website_revision_proposals
      FOR EACH ROW EXECUTE FUNCTION guard_website_maintenance_history();
    """)
    op.execute("""
    CREATE FUNCTION guard_website_revision_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE i integer;
    BEGIN
      IF TG_OP = 'DELETE' THEN
        IF OLD.website_proposal_id IS NOT NULL THEN
          RAISE EXCEPTION 'Website revision history cannot be deleted';
        END IF;
        RETURN OLD;
      END IF;
      IF NEW.website_proposal_id IS DISTINCT FROM OLD.website_proposal_id THEN
        RAISE EXCEPTION 'Website revision proposal identity is immutable';
      END IF;
      IF NEW.remote_media IS NOT NULL AND jsonb_typeof(NEW.remote_media) <> 'array' THEN
        RAISE EXCEPTION 'Website revision media receipts must be an array';
      END IF;
      IF OLD.website_proposal_id IS NOT NULL AND
         (NEW.delivery_id,NEW.expected_revision_id,NEW.article_version_id,NEW.mode,NEW.requested_by)
         IS DISTINCT FROM
         (OLD.delivery_id,OLD.expected_revision_id,OLD.article_version_id,
          OLD.mode,OLD.requested_by) THEN
        RAISE EXCEPTION 'Website revision input is immutable';
      END IF;
      IF OLD.remote_media IS NOT NULL AND NEW.remote_media IS DISTINCT FROM OLD.remote_media THEN
        RAISE EXCEPTION 'Website revision media receipts are immutable';
      END IF;
      IF NEW.website_result_evidence IS NOT NULL AND
         jsonb_typeof(NEW.website_result_evidence) <> 'array' THEN
        RAISE EXCEPTION 'Website revision evidence must be an array';
      END IF;
      IF OLD.website_result_evidence IS NOT NULL THEN
        IF NEW.website_result_evidence IS NULL OR
           jsonb_array_length(NEW.website_result_evidence)
           < jsonb_array_length(OLD.website_result_evidence) THEN
          RAISE EXCEPTION 'Website revision evidence is append-only';
        END IF;
        FOR i IN 0..jsonb_array_length(OLD.website_result_evidence)-1 LOOP
          IF NEW.website_result_evidence->i IS DISTINCT FROM OLD.website_result_evidence->i THEN
            RAISE EXCEPTION 'Website revision evidence is append-only';
          END IF;
        END LOOP;
      END IF;
      RETURN NEW;
    END $$;
    """)
    op.execute("""
    CREATE TRIGGER website_revision_evidence_immutable
      BEFORE UPDATE OR DELETE ON studio_wordpress_revisions
      FOR EACH ROW EXECUTE FUNCTION guard_website_revision_evidence();
    """)
    op.execute(typed_revision_guard_sql())


def downgrade():
    op.execute(
        "LOCK TABLE website_observations, website_revision_proposals, "
        "studio_wordpress_revisions IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""DO $$ BEGIN
      IF EXISTS(SELECT 1 FROM website_observations)
         OR EXISTS(SELECT 1 FROM website_revision_proposals)
         OR EXISTS(SELECT 1 FROM studio_wordpress_revisions
                   WHERE website_proposal_id IS NOT NULL OR remote_media IS NOT NULL
                     OR website_result_evidence IS NOT NULL) THEN
        RAISE EXCEPTION 'Refusing to remove recorded website maintenance history';
      END IF;
    END $$""")
    # Restore the exact legacy body while all new-history tables remain locked.
    op.execute(
        LEGACY_REVISION_GUARD_SQL.replace(
            "CREATE FUNCTION protect_wordpress_revision_evidence()",
            "CREATE OR REPLACE FUNCTION protect_wordpress_revision_evidence()",
            1,
        )
    )
    op.execute("DROP TRIGGER website_revision_evidence_immutable ON studio_wordpress_revisions")
    op.execute("DROP FUNCTION guard_website_revision_evidence()")
    op.drop_column("studio_wordpress_revisions", "website_result_evidence")
    op.drop_column("studio_wordpress_revisions", "remote_media")
    op.drop_column("studio_wordpress_revisions", "website_proposal_id")
    op.drop_table("website_revision_proposals")
    op.drop_table("website_observations")
    op.execute("DROP FUNCTION guard_website_maintenance_history()")
