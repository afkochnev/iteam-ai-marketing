"""Structured claim verification and append-only raw model response evidence."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261203_0044"
down_revision = "20261203_0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "marketing_feedback_analyses", sa.Column("claim_verification", postgresql.JSONB())
    )
    op.execute("""
        CREATE FUNCTION protect_analysis_claim_verification() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.claim_verification IS NOT NULL
                AND NEW.claim_verification IS DISTINCT FROM OLD.claim_verification THEN
                RAISE EXCEPTION 'Structured claim verification is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER analysis_claim_verification_immutable BEFORE UPDATE ON
        marketing_feedback_analyses FOR EACH ROW
        EXECUTE FUNCTION protect_analysis_claim_verification()
    """)
    op.execute("""
        CREATE FUNCTION protect_model_response_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE old_events jsonb; new_events jsonb; item_index integer;
        BEGIN
            old_events := OLD.output_data->'model_response_attempts';
            new_events := NEW.output_data->'model_response_attempts';
            IF new_events IS NOT NULL AND jsonb_typeof(new_events) IS DISTINCT FROM 'array' THEN
                RAISE EXCEPTION 'Model response evidence must be an array' USING ERRCODE='23514';
            END IF;
            IF jsonb_typeof(old_events) = 'array' THEN
                IF jsonb_typeof(new_events) IS DISTINCT FROM 'array' THEN
                    RAISE EXCEPTION 'Model response evidence cannot be removed'
                        USING ERRCODE='23514';
                END IF;
                IF jsonb_array_length(new_events) < jsonb_array_length(old_events) THEN
                    RAISE EXCEPTION 'Model response evidence cannot be shortened'
                        USING ERRCODE='23514';
                END IF;
                FOR item_index IN 0..jsonb_array_length(old_events)-1 LOOP
                    IF new_events->item_index IS DISTINCT FROM old_events->item_index THEN
                        RAISE EXCEPTION 'Model response evidence is append-only'
                            USING ERRCODE='23514';
                    END IF;
                END LOOP;
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER model_response_evidence_append_only BEFORE UPDATE ON agent_runs
        FOR EACH ROW EXECUTE FUNCTION protect_model_response_evidence()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM marketing_feedback_analyses
                WHERE claim_verification IS NOT NULL)
                OR EXISTS (SELECT 1 FROM agent_runs
                    WHERE jsonb_typeof(output_data->'model_response_attempts') = 'array'
                    AND output_data->'model_response_attempts' <> '[]'::jsonb) THEN
                RAISE EXCEPTION 'Cannot downgrade: claim verification/raw history exists';
            END IF;
        END $$
    """)
    op.execute("DROP TRIGGER model_response_evidence_append_only ON agent_runs")
    op.execute("DROP FUNCTION protect_model_response_evidence()")
    op.execute("DROP TRIGGER analysis_claim_verification_immutable ON marketing_feedback_analyses")
    op.execute("DROP FUNCTION protect_analysis_claim_verification()")
    op.drop_column("marketing_feedback_analyses", "claim_verification")
