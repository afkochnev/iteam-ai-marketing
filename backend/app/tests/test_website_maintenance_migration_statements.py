"""Catch asyncpg-incompatible multi-command op.execute without a database connection."""

import ast
import importlib.util
import io
import re
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import MetaData

from alembic.migration import MigrationContext
from alembic.operations import Operations


def statements(sql):
    # Ignore semicolons inside dollar bodies, quoted strings/identifiers and comments.
    stripped = re.sub(
        r"(?P<dollar>\$(?:[A-Za-z_]\w*)?\$).*?(?P=dollar)"
        r"|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|--[^\n]*|/\*.*?\*/",
        " body ",
        sql,
        flags=re.DOTALL,
    )
    return [value.strip() for value in stripped.split(";") if value.strip()]


def migration():
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/20261204_0047_website_maintenance.py"
    )
    spec = importlib.util.spec_from_file_location("maintenance_migration_statement_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_each_execute_is_one_driver_command_with_plpgsql_body_preserved(direction):
    module = migration()
    executed = []

    def execute(sql):
        assert len(statements(sql)) == 1, "asyncpg prepares exactly one top-level SQL command"
        executed.append(sql.strip())

    module.op = Mock(execute=execute)
    getattr(module, direction)()
    if direction == "upgrade":
        assert [value.split()[0:2] for value in executed[:5]] == [
            ["CREATE", "FUNCTION"],
            ["CREATE", "TRIGGER"],
            ["CREATE", "TRIGGER"],
            ["CREATE", "FUNCTION"],
            ["CREATE", "TRIGGER"],
        ]
        assert len(executed) == 6
        assert executed[-1].startswith(
            "CREATE OR REPLACE FUNCTION protect_wordpress_revision_evidence()"
        )
        assert "Website proposal input is immutable" in executed[0]
        assert "Website revision evidence is append-only" in executed[3]
    else:
        assert executed[0].startswith("LOCK TABLE website_observations")
        assert executed[1].startswith("DO $$") and "Refusing to remove" in executed[1]


def test_dollar_body_internal_semicolons_do_not_hide_a_second_top_level_command():
    function = (
        "CREATE FUNCTION f() RETURNS void AS $body$ BEGIN RAISE NOTICE 'a;b'; "
        "END; $body$ LANGUAGE plpgsql;"
    )
    assert len(statements(function)) == 1
    assert (
        len(statements(function + "CREATE TRIGGER t AFTER UPDATE ON x EXECUTE FUNCTION f();")) == 2
    )


def test_offline_postgresql_ddl_keeps_one_model_named_unique_and_restrict_foreign_key():
    output = io.StringIO()
    metadata = MetaData(
        naming_convention={
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    context = MigrationContext.configure(
        dialect_name="postgresql",
        opts={
            "as_sql": True,
            "output_buffer": output,
            "target_metadata": metadata,
        },
    )
    with Operations.context(context):
        migration().upgrade()
    sql = output.getvalue()
    assert len(re.findall(r"UNIQUE\s*\(website_proposal_id\)", sql)) == 1
    assert "uq_studio_wordpress_revisions_website_proposal_id" in sql
    assert "uq_studio_wp_revision_website_proposal" not in sql
    assert re.search(
        r"FOREIGN KEY\(website_proposal_id\)\s+"
        r"REFERENCES website_revision_proposals \(id\) ON DELETE RESTRICT",
        sql,
    )


def test_empty_downgrade_restoration_keeps_exact_0041_body_and_legacy_fallback():
    original_path = Path(__file__).resolve().parents[2] / (
        "alembic/versions/20261128_0041_wordpress_publication_revisions.py"
    )
    tree = ast.parse(original_path.read_text(encoding="utf-8"))
    original = next(
        ast.literal_eval(node.args[0])
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "execute"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and "CREATE FUNCTION protect_wordpress_revision_evidence()" in str(node.args[0].value)
    )
    module = migration()
    assert module.LEGACY_REVISION_GUARD_SQL == original
    marker = "            IF OLD.phase = 'image' AND OLD.status IN ('running','unknown')"
    assert module.typed_revision_guard_sql().split(marker, 1)[1] == original.split(marker, 1)[1]
    assert "FOR UPDATE" not in module.TYPED_REVISION_ALLOWANCES_SQL
    assert "public." not in module.TYPED_REVISION_ALLOWANCES_SQL
    executed = []
    module.op = Mock(execute=executed.append)
    module.downgrade()
    restored = next(sql for sql in executed if sql.lstrip().startswith("CREATE OR REPLACE"))
    assert restored == original.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
