"""Official maintenance-bypass evidence contracts; every transport is mocked.

Repository and rule IDs below are synthetic unit fixtures, not live proof.
No GitHub request, CLI process, policy write, or repository mutation is executed.
"""

from __future__ import annotations

import copy
import json
import re
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hotfix_0045_release as hotfix

HEAD = "a" * 40
REPOSITORY_ID = 10420045
REPOSITORY_NODE = "R_kgDOFixture0045"
REPOSITORY_ENDPOINT = "repos/" + hotfix.REPO
BRANCH_ENDPOINT = REPOSITORY_ENDPOINT + "/branches/release%2F0045"
PROTECTION_ENDPOINT = "branches/release%2F0045/protection"
EVIDENCE_INVALID = "HOTFIX0045_MAINTENANCE_PR_BYPASS_EVIDENCE_INVALID"
EMPTY_ALLOWANCES = {"users": [], "teams": [], "apps": []}
REMOVE = object()


def protection():
    return {
        "enforce_admins": {"enabled": True},
        "allow_force_pushes": {"enabled": False},
        "allow_deletions": {"enabled": False},
        "required_conversation_resolution": {"enabled": True},
        "required_status_checks": {"strict": True, "contexts": sorted(hotfix.CHECKS)},
        "required_pull_request_reviews": {
            "required_approving_review_count": 0,
            "dismiss_stale_reviews": True,
        },
    }


def branch():
    return {"name": hotfix.MAINTENANCE, "protected": True, "commit": {"sha": HEAD}}


def graph_proof():
    return {
        "data": {
            "viewer": {
                "__typename": "User", "login": hotfix.OWNER, "databaseId": hotfix.OWNER_ID,
            },
            "repository": {
                "id": REPOSITORY_NODE, "databaseId": REPOSITORY_ID,
                "nameWithOwner": hotfix.REPO, "viewerPermission": "ADMIN",
                "owner": {"__typename": "User", "login": hotfix.OWNER},
                "ref": {
                    "name": hotfix.MAINTENANCE, "prefix": "refs/heads/",
                    "target": {"__typename": "Commit", "oid": HEAD},
                    "branchProtectionRule": {
                        "id": "BPR_kwDOFixture0045", "databaseId": 654321,
                        "pattern": hotfix.MAINTENANCE, "isAdminEnforced": True,
                        "bypassPullRequestAllowances": {
                            "totalCount": 0, "nodes": [],
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                        },
                    },
                },
            },
        },
    }


def change(document, path, value):
    target = document
    for part in path[:-1]:
        target = target[part]
    if value is REMOVE:
        del target[path[-1]]
    else:
        target[path[-1]] = value


class Transport:
    """Four fixture reads in order; an unexpected route never reaches gh."""

    def __init__(self):
        repository = {
            "id": REPOSITORY_ID, "node_id": REPOSITORY_NODE, "full_name": hotfix.REPO,
            "owner": {"type": "User", "login": hotfix.OWNER, "id": hotfix.OWNER_ID},
            "permissions": {"admin": True},
        }
        self.responses = [repository, branch(), graph_proof(), branch()]
        self.raw = {}
        self.failures = {}
        self.commands = []

    def command(self, arguments, **kwargs):
        self.commands.append(copy.deepcopy(arguments))
        index = len(self.commands) - 1
        endpoints = [REPOSITORY_ENDPOINT, BRANCH_ENDPOINT, "graphql", BRANCH_ENDPOINT]
        if (kwargs or type(arguments) is not list or index >= len(endpoints)
                or arguments[:4] != ["gh", "api", "--hostname", "github.com"]
                or arguments[4] != endpoints[index]):
            raise AssertionError("Unexpected external transport boundary")
        if index in self.failures:
            raise hotfix.ops.ReleaseError(self.failures[index])
        if index in self.raw:
            return self.raw[index]
        return json.dumps(self.responses[index])


class MaintenanceEvidenceTests(unittest.TestCase):
    @contextmanager
    def transport(self, fixture=None, policy=None):
        fixture = fixture if fixture is not None else Transport()
        policy = policy if policy is not None else protection()

        def rest(endpoint):
            self.assertEqual(endpoint, PROTECTION_ENDPOINT)
            return copy.deepcopy(policy)

        with (patch.object(hotfix.ops, "gh", side_effect=rest) as rest_read,
              patch.object(hotfix.ops, "command", side_effect=fixture.command) as cli_read):
            yield fixture, rest_read, cli_read

    def invalid(self, stage, path, value):
        fixture = Transport()
        change(fixture.responses[stage], path, value)
        with self.transport(fixture) as (_, rest_read, _):
            with self.assertRaisesRegex(hotfix.ops.ReleaseError, "^" + re.escape(EVIDENCE_INVALID) + "$"):
                hotfix.maintenance_policy()
        rest_read.assert_called_once_with(PROTECTION_ENDPOINT)
        self.assertEqual(len(fixture.commands), stage + 1)

    def test_explicit_empty_rest_allowances_keep_the_original_no_extra_io_path(self):
        policy = protection()
        policy["required_pull_request_reviews"]["bypass_pull_request_allowances"] = copy.deepcopy(EMPTY_ALLOWANCES)
        with self.transport(policy=policy) as (_, rest_read, cli_read), \
                patch.object(hotfix, "maintenance_pr_bypass_evidence") as evidence:
            self.assertIsNone(hotfix.maintenance_policy())
        rest_read.assert_called_once_with(PROTECTION_ENDPOINT)
        cli_read.assert_not_called()
        evidence.assert_not_called()

    def test_present_null_malformed_or_nonempty_rest_allowances_never_fall_back(self):
        invalid_values = (
            None, False, [], {}, {"users": [], "teams": []},
            {"users": [], "teams": [], "apps": None},
            {"users": [], "teams": [], "apps": [], "extra": []},
            {"users": [{"id": hotfix.OWNER_ID}], "teams": [], "apps": []},
            {"users": [], "teams": [{"id": 1}], "apps": []},
            {"users": [], "teams": [], "apps": [{"id": 1}]},
        )
        for value in invalid_values:
            with self.subTest(value=value):
                policy = protection()
                policy["required_pull_request_reviews"]["bypass_pull_request_allowances"] = value
                with self.transport(policy=policy) as (_, _, cli_read), \
                        patch.object(hotfix, "maintenance_pr_bypass_evidence") as evidence:
                    with self.assertRaisesRegex(hotfix.ops.ReleaseError, "^HOTFIX0045_MAINTENANCE_PR_BYPASS$"):
                        hotfix.maintenance_policy()
                cli_read.assert_not_called()
                evidence.assert_not_called()

    def test_only_absent_key_uses_four_explicit_official_reads_and_a_readonly_query(self):
        fixture = Transport()
        with (self.transport(fixture) as (_, rest_read, _),
              patch.object(hotfix, "maintenance_pr_bypass_evidence",
                           wraps=hotfix.maintenance_pr_bypass_evidence) as evidence,
              patch.dict("os.environ", {"GH_HOST": "foreign.invalid", "GH_REPO": "foreign/repo"})):
            self.assertIsNone(hotfix.maintenance_policy())
        rest_read.assert_called_once_with(PROTECTION_ENDPOINT)
        evidence.assert_called_once_with()
        self.assertEqual(len(fixture.commands), 4)
        self.assertEqual(fixture.commands[0], ["gh", "api", "--hostname", "github.com", REPOSITORY_ENDPOINT])
        for index in (1, 3):
            self.assertEqual(fixture.commands[index], ["gh", "api", "--hostname", "github.com", BRANCH_ENDPOINT])
        query_command = fixture.commands[2]
        self.assertEqual(query_command[:5], ["gh", "api", "--hostname", "github.com", "graphql"])
        parameters = query_command[5:]
        self.assertEqual(parameters[::2], ["-f"] * 4)
        self.assertEqual(dict(value.split("=", 1) for value in parameters[1::2]), {
            "query": hotfix.MAINTENANCE_BYPASS_QUERY,
            "owner": "afkochnev", "name": "iteam-ai-marketing",
            "ref": "refs/heads/release/0045",
        })
        query = hotfix.MAINTENANCE_BYPASS_QUERY
        self.assertRegex(query.lstrip(), r"^query\s")
        self.assertNotRegex(query, r"\bmutation\b")
        self.assertIn("ref(qualifiedName: $ref)", query)
        self.assertIn("branchProtectionRule", query)
        self.assertIn("bypassPullRequestAllowances(first: 100)", query)
        self.assertIn("totalCount nodes { id } pageInfo { hasNextPage endCursor }", query)

    def test_applicable_ref_rule_does_not_depend_on_a_hardcoded_rule_id(self):
        for node, database_id in (("BPR_kwDOFixture0045", 654321), ("another-opaque-rule-id", 987654)):
            fixture = Transport()
            rule = fixture.responses[2]["data"]["repository"]["ref"]["branchProtectionRule"]
            rule.update(id=node, databaseId=database_id)
            fixture.responses[2]["errors"] = []
            with self.subTest(rule=node), self.transport(fixture):
                self.assertIsNone(hotfix.maintenance_policy())
            self.assertEqual(len(fixture.commands), 4)

    def test_rest_repository_identity_owner_and_admin_permission_are_required(self):
        cases = (
            (("full_name",), "foreign/repo"),
            (("id",), 0), (("id",), True), (("id",), None), (("id",), REMOVE),
            (("node_id",), ""), (("node_id",), None), (("node_id",), REMOVE),
            (("owner",), None), (("owner",), REMOVE),
            (("owner", "type"), "Organization"), (("owner", "login"), "other"),
            (("owner", "id"), 1), (("owner", "id"), True), (("owner", "id"), REMOVE),
            (("permissions",), None), (("permissions",), REMOVE),
            (("permissions", "admin"), False), (("permissions", "admin"), 1),
            (("permissions", "admin"), REMOVE),
        )
        for path, value in cases:
            with self.subTest(path=path, value=value):
                self.invalid(0, path, value)

    def test_initial_and_fresh_rest_heads_require_the_same_protected_exact_branch(self):
        cases = (
            (("name",), "main"), (("name",), REMOVE),
            (("protected",), False), (("protected",), 1), (("protected",), REMOVE),
            (("commit",), None), (("commit",), REMOVE),
            (("commit", "sha"), "not-a-sha"), (("commit", "sha"), REMOVE),
        )
        for stage in (1, 3):
            for path, value in cases:
                with self.subTest(stage=stage, path=path, value=value):
                    self.invalid(stage, path, value)
        self.invalid(3, ("commit", "sha"), "b" * 40)

    def test_graphql_top_level_errors_and_partial_data_never_prove_empty_allowances(self):
        cases = (
            (("errors",), None), (("errors",), {}), (("errors",), False),
            (("errors",), [{"message": "partial authorization failure"}]),
            (("extensions",), {}), (("data",), None), (("data",), REMOVE),
            (("data", "viewer"), None), (("data", "repository"), None),
            (("data", "unexpected"), {}),
        )
        for path, value in cases:
            with self.subTest(path=path, value=value):
                self.invalid(2, path, value)

    def test_graphql_viewer_repository_owner_and_ids_cannot_be_substituted(self):
        repository = ("data", "repository")
        viewer = ("data", "viewer")
        cases = (
            (viewer + ("__typename",), "Organization"),
            (viewer + ("login",), "other"),
            (viewer + ("databaseId",), hotfix.OWNER_ID + 1),
            (viewer + ("databaseId",), True),
            (repository + ("id",), "foreign-node"),
            (repository + ("databaseId",), REPOSITORY_ID + 1),
            (repository + ("databaseId",), True),
            (repository + ("nameWithOwner",), "foreign/repo"),
            (repository + ("viewerPermission",), "WRITE"),
            (repository + ("owner", "__typename"), "Organization"),
            (repository + ("owner", "login"), "other"),
        )
        for path, value in cases:
            with self.subTest(path=path, value=value):
                self.invalid(2, path, value)

    def test_graphql_exact_ref_commit_and_applicable_rule_must_be_complete(self):
        ref = ("data", "repository", "ref")
        rule = ref + ("branchProtectionRule",)
        cases = (
            (ref + ("name",), "main"), (ref + ("prefix",), "refs/tags/"),
            (ref + ("target", "__typename"), "Tag"),
            (ref + ("target", "oid"), "b" * 40),
            (rule + ("id",), ""), (rule + ("id",), " "),
            (rule + ("id",), 42),
            (rule + ("databaseId",), 0), (rule + ("databaseId",), True),
            (rule + ("pattern",), "release/*"), (rule + ("pattern",), "main"),
            (rule + ("isAdminEnforced",), False), (rule + ("isAdminEnforced",), 1),
        )
        for path, value in cases:
            with self.subTest(path=path, value=value):
                self.invalid(2, path, value)

    def test_allowance_count_nodes_and_pagination_require_explicit_complete_zero(self):
        actors = ("data", "repository", "ref", "branchProtectionRule", "bypassPullRequestAllowances")
        cases = (
            (actors + ("totalCount",), False), (actors + ("totalCount",), 1),
            (actors + ("totalCount",), -1), (actors + ("totalCount",), "0"),
            (actors + ("nodes",), None), (actors + ("nodes",), {}),
            (actors + ("nodes",), [{"id": "BPA_fixture"}]),
            (actors + ("pageInfo", "hasNextPage"), True),
            (actors + ("pageInfo", "hasNextPage"), 0),
            (actors + ("pageInfo", "endCursor"), ""),
            (actors + ("pageInfo", "endCursor"), "cursor"),
        )
        for path, value in cases:
            with self.subTest(path=path, value=value):
                self.invalid(2, path, value)

    def test_every_requested_graphql_object_rejects_missing_null_and_extra_fields(self):
        baseline = graph_proof()
        objects = (
            (), ("data",), ("data", "viewer"), ("data", "repository"),
            ("data", "repository", "owner"), ("data", "repository", "ref"),
            ("data", "repository", "ref", "target"),
            ("data", "repository", "ref", "branchProtectionRule"),
            ("data", "repository", "ref", "branchProtectionRule", "bypassPullRequestAllowances"),
            ("data", "repository", "ref", "branchProtectionRule", "bypassPullRequestAllowances", "pageInfo"),
        )
        for object_path in objects:
            target = baseline
            for part in object_path:
                target = target[part]
            for field in target:
                for value in (REMOVE, None):
                    if value is None and target[field] is None:
                        continue  # endCursor must be explicitly null; omission still fails.
                    with self.subTest(object=object_path, field=field, mutation=value):
                        self.invalid(2, object_path + (field,), value)
            with self.subTest(object=object_path, mutation="extra"):
                self.invalid(2, object_path + ("unexpected",), {})
            if object_path:
                for malformed in (False, [], "partial"):
                    with self.subTest(object=object_path, mutation=malformed):
                        self.invalid(2, object_path, malformed)

    def test_cli_failure_at_any_read_is_closed_and_never_retried(self):
        for stage in range(4):
            for code in ("EXTERNAL_COMMAND_FAILED", "TOOL_UNAVAILABLE"):
                fixture = Transport()
                fixture.failures[stage] = code
                with self.subTest(stage=stage, code=code), self.transport(fixture):
                    with self.assertRaisesRegex(hotfix.ops.ReleaseError, "^" + code + "$"):
                        hotfix.maintenance_policy()
                self.assertEqual(len(fixture.commands), stage + 1)

    def test_strict_json_and_nontext_transport_failures_are_closed_at_every_read(self):
        cases = (
            ("", "HOTFIX0045_INVALID_JSON"),
            ("{", "HOTFIX0045_INVALID_JSON"),
            ("NaN", "HOTFIX0045_INVALID_JSON"),
            ('{"duplicate":1,"duplicate":2}', "HOTFIX0045_DUPLICATE_JSON_KEY"),
            (None, EVIDENCE_INVALID), (b"{}", EVIDENCE_INVALID), ({}, EVIDENCE_INVALID),
        )
        for stage in range(4):
            for raw, code in cases:
                fixture = Transport()
                fixture.raw[stage] = raw
                with self.subTest(stage=stage, raw=raw), self.transport(fixture):
                    with self.assertRaisesRegex(hotfix.ops.ReleaseError, "^" + re.escape(code) + "$"):
                        hotfix.maintenance_policy()
                self.assertEqual(len(fixture.commands), stage + 1)

    def test_existing_policy_guards_fail_before_new_evidence_reads(self):
        cases = (
            (("enforce_admins", "enabled"), False, "MAINTENANCE_BYPASS_POLICY"),
            (("allow_force_pushes", "enabled"), True, "MAINTENANCE_BYPASS_POLICY"),
            (("allow_deletions", "enabled"), True, "MAINTENANCE_BYPASS_POLICY"),
            (("required_conversation_resolution", "enabled"), False, "MAINTENANCE_BYPASS_POLICY"),
            (("required_status_checks", "strict"), False, "MAINTENANCE_CHECKS_MISSING"),
            (("required_status_checks", "contexts"), ["backend", "frontend"], "MAINTENANCE_CHECKS_MISSING"),
            (("required_pull_request_reviews",), None, "MAINTENANCE_PR_POLICY_MISSING"),
            (("required_pull_request_reviews", "required_approving_review_count"), True, "MAINTENANCE_PR_POLICY_MISSING"),
            (("required_pull_request_reviews", "required_approving_review_count"), 1, "MAINTENANCE_PR_POLICY_MISSING"),
            (("required_pull_request_reviews", "dismiss_stale_reviews"), False, "MAINTENANCE_PR_POLICY_MISSING"),
        )
        for explicit in (False, True):
            for path, value, code in cases:
                policy = protection()
                if explicit:
                    policy["required_pull_request_reviews"]["bypass_pull_request_allowances"] = copy.deepcopy(EMPTY_ALLOWANCES)
                change(policy, path, value)
                with self.subTest(explicit=explicit, path=path), self.transport(policy=policy) as (_, _, cli_read):
                    with self.assertRaisesRegex(hotfix.ops.ReleaseError, "^HOTFIX0045_" + code + "$"):
                        hotfix.maintenance_policy()
                cli_read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
