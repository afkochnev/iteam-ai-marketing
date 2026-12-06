#!/usr/bin/env python3
"""Verify one schema-static 0045 hotfix. No sign, deploy or settings commands."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import release_ops as ops
from hotfix_0045_profiles import (
    BASELINE, CHECKS, LEGACY_PROFILE, MAINTENANCE, PROFILES, REPO, SCHEMA, get_profile,
)

OWNER = "afkochnev"
OWNER_ID = 186186368
# Historical public constants/defaults remain the exact V1 profile.
APP_SHA = PROFILES[LEGACY_PROFILE].app_sha
APP_TREE = PROFILES[LEGACY_PROFILE].app_tree
CI_RUN = PROFILES[LEGACY_PROFILE].ci_run
CI_NUMBER = PROFILES[LEGACY_PROFILE].ci_number
CI_BRANCH = PROFILES[LEGACY_PROFILE].ci_branch
SOURCE_ARTIFACT = "hotfix-0045-source-" + APP_SHA
APPROVED_ARTIFACT = "approved-hotfix-0045-release"
MAX_BYTES = 4 * 1024 * 1024
SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")

# Query the applicable rule through the exact ref, never a guessed rule/pattern
# search. The explicit empty connection is evidence; REST omission is not.
MAINTENANCE_BYPASS_QUERY = """query Verify0045MaintenanceBypass($owner: String!, $name: String!, $ref: String!) {
  viewer { __typename login databaseId }
  repository(owner: $owner, name: $name) {
    id databaseId nameWithOwner viewerPermission owner { __typename login }
    ref(qualifiedName: $ref) {
      name prefix target { __typename oid }
      branchProtectionRule {
        id databaseId pattern isAdminEnforced
        bypassPullRequestAllowances(first: 100) {
          totalCount nodes { id } pageInfo { hasNextPage endCursor }
        }
      }
    }
  }
}"""


def require(value: Any, code: str) -> None:
    ops.require(value, "HOTFIX0045_" + code)


def positive(value: Any) -> int:
    require(type(value) is int and value > 0, "INVALID_ID")
    return value


def timestamp(value: Any) -> datetime:
    require(isinstance(value, str), "INVALID_TIME")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(result.utcoffset() is not None, "INVALID_TIME")
        return result.astimezone(UTC)
    except (ValueError, OverflowError):
        raise ops.ReleaseError("HOTFIX0045_INVALID_TIME") from None


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def encoded(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def same_json(left: Any, right: Any) -> bool:
    return encoded(left) == encoded(right)


def save_new(path: Path, value: Any) -> None:
    # Native Windows verification must not depend on generic deployment locks,
    # fchmod, or opening a directory fd. Never replace an existing result.
    data = encoded(value)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def parse(data: bytes) -> Any:
    require(0 < len(data) <= MAX_BYTES, "INVALID_JSON")

    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "DUPLICATE_JSON_KEY")
            result[key] = value
        return result

    def constant(_value):
        raise ops.ReleaseError("HOTFIX0045_INVALID_JSON")

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, UnicodeError, RecursionError):
        raise ops.ReleaseError("HOTFIX0045_INVALID_JSON") from None


def pages(endpoint: str, key: str) -> list[dict[str, Any]]:
    result = []
    for page in range(1, 11):
        separator = "&" if "?" in endpoint else "?"
        value = ops.gh(f"{endpoint}{separator}per_page=100&page={page}")
        require(type(value) is dict and type(value.get("total_count")) is int
                and type(value.get(key)) is list, "INVALID_LIST")
        result.extend(value[key])
        require(len(result) <= value["total_count"] <= 1000, "INVALID_LIST")
        if len(result) == value["total_count"]:
            return result
        require(len(value[key]) == 100, "INCOMPLETE_LIST")
    raise ops.ReleaseError("HOTFIX0045_INCOMPLETE_LIST")


def repository(info: dict[str, Any]) -> None:
    home, head = info.get("repository"), info.get("head_repository")
    require(type(home) is dict and type(head) is dict
            and home.get("full_name") == head.get("full_name") == REPO
            and type(home.get("id")) is int and home["id"] > 0
            and type(head.get("id")) is int and home["id"] == head["id"], "FOREIGN_REPOSITORY")


def trusted_run(run_id: int, workflow: str, *, completed: bool = True) -> dict[str, Any]:
    info = ops.gh(f"actions/runs/{positive(run_id)}")
    require(type(info) is dict, "UNTRUSTED_WORKFLOW")
    repository(info)
    require(info.get("id") == run_id and type(info.get("id")) is int
            and info.get("path") == ".github/workflows/" + workflow
            and info.get("event") == "workflow_dispatch" and info.get("head_branch") == "main"
            and isinstance(info.get("head_sha"), str) and SHA.fullmatch(info["head_sha"]),
            "UNTRUSTED_WORKFLOW")
    require(type(info.get("run_attempt")) is int and info["run_attempt"] == 1,
            "RERUN_FORBIDDEN")
    require((info.get("status"), info.get("conclusion")) ==
            (("completed", "success") if completed else ("in_progress", None)),
            "WORKFLOW_NOT_SUCCESSFUL")
    require(timestamp(info.get("run_started_at")) <= timestamp(info.get("updated_at"))
            <= datetime.now(UTC), "INVALID_TIME")
    return info


def protected_branch(name: str) -> dict[str, Any]:
    value = ops.gh("branches/" + quote(name, safe=""))
    require(type(value) is dict and value.get("name") == name
            and value.get("protected") is True and type(value.get("commit")) is dict,
            "BRANCH_NOT_PROTECTED")
    return value


def check_ci(info: dict[str, Any], sha: str, branch: str) -> None:
    require(type(info) is dict, "EXACT_CI_REQUIRED")
    repository(info)
    require(type(info.get("id")) is int and info["id"] > 0
            and type(info.get("run_number")) is int and info["run_number"] > 0
            and type(info.get("run_attempt")) is int and info["run_attempt"] == 1
            and info.get("path") == ".github/workflows/ci.yml"
            and info.get("event") == "push" and info.get("head_sha") == sha
            and info.get("head_branch") == branch
            and info.get("status") == "completed" and info.get("conclusion") == "success",
            "EXACT_CI_REQUIRED")
    jobs = pages(f"actions/runs/{info['id']}/attempts/1/jobs", "jobs")
    for name in CHECKS:
        matching = [job for job in jobs if type(job) is dict and job.get("name") == name]
        require(len(matching) == 1 and matching[0].get("status") == "completed"
                and matching[0].get("conclusion") == "success"
                and matching[0].get("run_id") == info["id"]
                and matching[0].get("head_sha") == sha, "CI_CHECKS_NOT_GREEN")


def exact_ci(profile: str = LEGACY_PROFILE) -> None:
    pinned = get_profile(profile)
    info = ops.gh(f"actions/runs/{pinned.ci_run}")
    require(type(info) is dict and type(info.get("id")) is int and info["id"] == pinned.ci_run
            and type(info.get("run_number")) is int and info["run_number"] == pinned.ci_number,
            "EXACT_CI_REQUIRED")
    check_ci(info, pinned.app_sha, pinned.ci_branch)


def acceptance_ci(merge_sha: str) -> dict[str, Any]:
    endpoint = ("actions/workflows/ci.yml/runs?branch=" + quote(MAINTENANCE, safe="")
                + "&event=push&head_sha=" + merge_sha)
    matches = [run for run in pages(endpoint, "workflow_runs")
               if type(run) is dict and run.get("head_sha") == merge_sha]
    require(len(matches) == 1, "ACCEPTANCE_CI_MISSING_OR_AMBIGUOUS")
    run = ops.gh(f"actions/runs/{positive(matches[0].get('id'))}")
    require(type(run) is dict and type(run.get("id")) is int
            and run["id"] == matches[0]["id"], "EXACT_CI_REQUIRED")
    check_ci(run, merge_sha, MAINTENANCE)
    return run


def source(acceptance_pr: int, control_sha: str, *,
           profile: str = LEGACY_PROFILE) -> dict[str, Any]:
    pinned = get_profile(profile)
    positive(acceptance_pr)
    require(isinstance(control_sha, str) and SHA.fullmatch(control_sha)
            and control_sha not in {pinned.app_sha, pinned.app_parent, pinned.acceptance_base, BASELINE}, "INVALID_CONTROL_SHA")
    ops.accepted(control_sha)
    protected_branch("main")
    branch = protected_branch(MAINTENANCE)
    pr = ops.gh(f"pulls/{acceptance_pr}")
    require(type(pr) is dict and type(pr.get("number")) is int
            and pr["number"] == acceptance_pr and pr.get("merged") is True
            and pr.get("state") == "closed" and pr.get("merged_at") is not None,
            "ACCEPTANCE_PR_NOT_MERGED")
    for side in ("head", "base"):
        repo = (pr.get(side) or {}).get("repo") or {}
        require(repo.get("full_name") == REPO and type(repo.get("id")) is int
                and repo["id"] > 0, "ACCEPTANCE_PR_FOREIGN_REPOSITORY")
    require(pr["head"]["repo"]["id"] == pr["base"]["repo"]["id"],
            "ACCEPTANCE_PR_FOREIGN_REPOSITORY")
    require(pr["head"].get("sha") == pinned.app_sha and pr["base"].get("ref") == MAINTENANCE,
            "ACCEPTANCE_PR_WRONG_SOURCE")
    owner = pr.get("merged_by") or {}
    require(owner.get("login") == OWNER and owner.get("type") == "User"
            and type(owner.get("id")) is int and owner["id"] == OWNER_ID,
            "OWNER_ACCEPTANCE_REQUIRED")
    merge_sha = pr.get("merge_commit_sha")
    require(isinstance(merge_sha, str) and SHA.fullmatch(merge_sha), "INVALID_MERGE_SHA")
    require(branch["commit"].get("sha") == merge_sha, "MAINTENANCE_HEAD_CHANGED")
    merge = ops.gh("commits/" + merge_sha)
    app = ops.gh("commits/" + pinned.app_sha)
    require(type(merge) is dict and merge.get("sha") == merge_sha
            and [parent.get("sha") for parent in merge.get("parents", [])]
            == [pinned.acceptance_base, pinned.app_sha]
            and (merge.get("commit") or {}).get("tree", {}).get("sha") == pinned.app_tree,
            "MERGE_ANCESTRY_OR_TREE_CHANGED")
    require(type(app) is dict and app.get("sha") == pinned.app_sha
            and [parent.get("sha") for parent in app.get("parents", [])] == [pinned.app_parent]
            and (app.get("commit") or {}).get("tree", {}).get("sha") == pinned.app_tree,
            "APP_ANCESTRY_OR_TREE_CHANGED")
    exact_ci(profile)
    accepted_merge_ci = acceptance_ci(merge_sha)
    lineage = ({"app_parent_sha": pinned.app_parent,
                "acceptance_base_sha": pinned.acceptance_base} if pinned.version == 2 else {})
    return {"version": pinned.version, **pinned.identity, **lineage,
            "kind": "HOTFIX_0045_SOURCE", "repository": REPO,
            "app_sha": pinned.app_sha, "tree": pinned.app_tree, "baseline_sha": BASELINE, "schema": SCHEMA,
            "ci_run_id": pinned.ci_run, "ci_run_number": pinned.ci_number, "acceptance_pr": acceptance_pr,
            "acceptance_ci_run_id": accepted_merge_ci["id"],
            "acceptance_ci_run_number": accepted_merge_ci["run_number"],
            "merge_sha": merge_sha, "maintenance_branch": MAINTENANCE,
            "control_workflow_sha": control_sha}


def current_source(acceptance_pr: int, *, profile: str = LEGACY_PROFILE) -> dict[str, Any]:
    require(os.environ.get("GITHUB_REPOSITORY") == REPO
            and os.environ.get("GITHUB_REF") == "refs/heads/main"
            and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
            and os.environ.get("GITHUB_WORKFLOW_REF") ==
            f"{REPO}/.github/workflows/release-images.yml@refs/heads/main", "UNTRUSTED_CONTEXT")
    raw_id = os.environ.get("GITHUB_RUN_ID", "")
    require(raw_id.isdecimal() and not raw_id.startswith("0"), "INVALID_ID")
    info = trusted_run(int(raw_id), "release-images.yml", completed=False)
    require(os.environ.get("GITHUB_SHA") == info["head_sha"], "CONTROL_CONTEXT_CHANGED")
    return source(acceptance_pr, info["head_sha"], profile=profile)


def maintenance_pr_bypass_evidence() -> None:
    """Require fresh, complete official evidence when REST omits allowances.

    This is read-only and uses normal gh authentication. No error, missing field
    or partial connection can be interpreted as an empty actor list.
    """
    code = "MAINTENANCE_PR_BYPASS_EVIDENCE_INVALID"

    def read(endpoint: str, *parameters: str) -> Any:
        raw = ops.command(["gh", "api", "--hostname", "github.com", endpoint, *parameters])
        require(type(raw) is str, code)
        return parse(raw.encode("utf-8"))

    def obj(value: Any, fields: set[str]) -> dict[str, Any]:
        require(type(value) is dict and set(value) == fields, code)
        return value

    def head(value: Any) -> str:
        require(type(value) is dict and value.get("name") == MAINTENANCE
                and value.get("protected") is True and type(value.get("commit")) is dict, code)
        result = value["commit"].get("sha")
        require(type(result) is str and SHA.fullmatch(result), code)
        return result

    home = read("repos/" + REPO)
    require(type(home) is dict and home.get("full_name") == REPO
            and type(home.get("id")) is int and home["id"] > 0
            and type(home.get("node_id")) is str and bool(home["node_id"])
            and type(home.get("permissions")) is dict
            and home["permissions"].get("admin") is True, code)
    owner = home.get("owner")
    require(type(owner) is dict and owner.get("type") == "User" and owner.get("login") == OWNER
            and type(owner.get("id")) is int and owner["id"] == OWNER_ID, code)
    endpoint = "repos/" + REPO + "/branches/" + quote(MAINTENANCE, safe="")
    expected_head = head(read(endpoint))
    repo_owner, repo_name = REPO.split("/", 1)
    proof = read("graphql", "-f", "query=" + MAINTENANCE_BYPASS_QUERY,
                 "-f", "owner=" + repo_owner, "-f", "name=" + repo_name,
                 "-f", "ref=refs/heads/" + MAINTENANCE)
    require(type(proof) is dict and set(proof) in ({"data"}, {"data", "errors"}), code)
    if "errors" in proof:
        require(type(proof["errors"]) is list and not proof["errors"], code)
    data = obj(proof["data"], {"viewer", "repository"})
    viewer = obj(data["viewer"], {"__typename", "login", "databaseId"})
    require(viewer["__typename"] == "User" and viewer["login"] == OWNER
            and type(viewer["databaseId"]) is int and viewer["databaseId"] == OWNER_ID, code)
    repo = obj(data["repository"], {"id", "databaseId", "nameWithOwner", "viewerPermission", "owner", "ref"})
    require(repo["id"] == home["node_id"] and type(repo["databaseId"]) is int
            and repo["databaseId"] == home["id"] and repo["nameWithOwner"] == REPO
            and repo["viewerPermission"] == "ADMIN", code)
    graph_owner = obj(repo["owner"], {"__typename", "login"})
    require(graph_owner == {"__typename": "User", "login": OWNER}, code)
    ref = obj(repo["ref"], {"name", "prefix", "target", "branchProtectionRule"})
    require(ref["name"] == MAINTENANCE and ref["prefix"] == "refs/heads/", code)
    target = obj(ref["target"], {"__typename", "oid"})
    require(target == {"__typename": "Commit", "oid": expected_head}, code)
    rule = obj(ref["branchProtectionRule"],
               {"id", "databaseId", "pattern", "isAdminEnforced", "bypassPullRequestAllowances"})
    require(type(rule["id"]) is str and bool(rule["id"].strip())
            and type(rule["databaseId"]) is int and rule["databaseId"] > 0
            and rule["pattern"] == MAINTENANCE and rule["isAdminEnforced"] is True, code)
    actors = obj(rule["bypassPullRequestAllowances"], {"totalCount", "nodes", "pageInfo"})
    require(type(actors["totalCount"]) is int and actors["totalCount"] == 0
            and type(actors["nodes"]) is list and not actors["nodes"], code)
    page = obj(actors["pageInfo"], {"hasNextPage", "endCursor"})
    require(page["hasNextPage"] is False and page["endCursor"] is None, code)
    require(head(read(endpoint)) == expected_head, code)


def maintenance_policy() -> None:
    value = ops.gh("branches/" + quote(MAINTENANCE, safe="") + "/protection")
    require(type(value) is dict, "MAINTENANCE_POLICY_MISSING")
    for key, enabled in (("enforce_admins", True), ("allow_force_pushes", False),
                         ("allow_deletions", False), ("required_conversation_resolution", True)):
        require(type(value.get(key)) is dict and value[key].get("enabled") is enabled,
                "MAINTENANCE_BYPASS_POLICY")
    checks = value.get("required_status_checks") or {}
    require(checks.get("strict") is True and type(checks.get("contexts")) is list
            and set(checks["contexts"]) == CHECKS, "MAINTENANCE_CHECKS_MISSING")
    reviews = value.get("required_pull_request_reviews")
    require(type(reviews) is dict
            and type(reviews.get("required_approving_review_count")) is int
            and reviews["required_approving_review_count"] == 0
            and reviews.get("dismiss_stale_reviews") is True,
            "MAINTENANCE_PR_POLICY_MISSING")
    if "bypass_pull_request_allowances" in reviews:
        require(reviews["bypass_pull_request_allowances"] == {"users": [], "teams": [], "apps": []},
                "MAINTENANCE_PR_BYPASS")
    else:
        maintenance_pr_bypass_evidence()


def production_policy() -> None:
    ops.gates()
    value = ops.gh("environments/production")
    require(type(value) is dict and value.get("can_admins_bypass") is False
            and type(value.get("deployment_branch_policy")) is dict
            and value["deployment_branch_policy"].get("protected_branches") is True
            and value["deployment_branch_policy"].get("custom_branch_policies") is False,
            "PRODUCTION_BYPASS_POLICY")
    rules = value.get("protection_rules")
    require(type(rules) is list, "PRODUCTION_OWNER_POLICY")
    reviews = [entry for rule in rules if type(rule) is dict
               and rule.get("type") == "required_reviewers" for entry in rule.get("reviewers", [])]
    require(len(reviews) == 1 and reviews[0].get("type") == "User"
            and (reviews[0].get("reviewer") or {}).get("login") == OWNER
            and type((reviews[0].get("reviewer") or {}).get("id")) is int
            and reviews[0]["reviewer"]["id"] == OWNER_ID, "PRODUCTION_OWNER_POLICY")


def artifact_metadata(item_id: int, run: dict[str, Any], name: str) -> dict[str, Any]:
    item = ops.gh(f"actions/artifacts/{positive(item_id)}")
    require(type(item) is dict, "ARTIFACT_MISMATCH")
    origin = item.get("workflow_run") or {}
    require(type(item.get("id")) is int and item["id"] == item_id and item.get("name") == name
            and origin.get("id") == run["id"] and origin.get("head_sha") == run["head_sha"]
            and origin.get("head_branch") == "main"
            and origin.get("repository_id") == origin.get("head_repository_id")
            == run["repository"]["id"] and type(item.get("size_in_bytes")) is int
            and 0 < item["size_in_bytes"] <= MAX_BYTES
            and isinstance(item.get("digest"), str) and DIGEST.fullmatch(item["digest"]),
            "ARTIFACT_MISMATCH")
    require(item.get("expired") is False and timestamp(item.get("expires_at")) > datetime.now(UTC)
            and timestamp(run["run_started_at"]) <= timestamp(item.get("created_at"))
            <= timestamp(item.get("updated_at")) <= timestamp(run["updated_at"]), "ARTIFACT_EXPIRED")
    return item


def download_archive(item_id: int, destination: Path) -> None:
    try:
        with destination.open("xb") as stream:
            result = subprocess.run(["gh", "api", f"repos/{REPO}/actions/artifacts/{item_id}/zip"],
                                    stdout=stream, stderr=subprocess.PIPE, check=False, timeout=120)
        require(result.returncode == 0, "ARTIFACT_DOWNLOAD_FAILED")
    except (OSError, subprocess.SubprocessError):
        raise ops.ReleaseError("HOTFIX0045_ARTIFACT_DOWNLOAD_FAILED") from None


def artifact(run: dict[str, Any], name: str, names: set[str]) -> dict[str, bytes]:
    matching = [item for item in pages(f"actions/runs/{run['id']}/artifacts", "artifacts")
                if type(item) is dict and item.get("name") == name]
    require(len(matching) == 1, "ARTIFACT_AMBIGUOUS_OR_MISSING")
    metadata = artifact_metadata(matching[0].get("id"), run, name)
    with tempfile.TemporaryDirectory(prefix="iteam-hotfix0045-artifact-") as temporary:
        path = Path(temporary) / "artifact.zip"
        download_archive(metadata["id"], path)
        require(path.stat().st_size == metadata["size_in_bytes"] <= MAX_BYTES,
                "ARTIFACT_DIGEST_MISMATCH")
        data = path.read_bytes()
    require(sha256(data) == metadata["digest"] and
            artifact_metadata(metadata["id"], run, name) == metadata, "ARTIFACT_CHANGED")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            require(len(entries) == len(names) and {e.filename for e in entries} == names,
                    "UNSAFE_ARCHIVE")
            for entry in entries:
                require(not entry.is_dir() and not entry.flag_bits & 1
                        and stat.S_IFMT(entry.external_attr >> 16) in {0, stat.S_IFREG}
                        and 0 < entry.file_size <= MAX_BYTES, "UNSAFE_ARCHIVE")
            require(sum(e.file_size for e in entries) <= MAX_BYTES, "UNSAFE_ARCHIVE")
            return {entry.filename: archive.read(entry) for entry in entries}
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError):
        raise ops.ReleaseError("HOTFIX0045_UNSAFE_ARCHIVE") from None


def validate_profile_binding(value: Any, profile: str = LEGACY_PROFILE) -> None:
    """Bind review/signing bytes to an allowlisted profile; no external I/O.

    This is additional to prepare/verify_approved, never a substitute for their
    live CI, artifacts, signatures, policy and owner-approval verification.
    """
    pinned = get_profile(profile)
    require(type(value) is dict and type(value.get("source")) is dict,
            "PROFILE_BINDING_MISMATCH")
    source_value = value["source"]
    require(set(value) == {"version", "release_type", "repository", "release_sha", "build_run_id",
            "build_attempt", "build_workflow_sha", "alembic_head", "frontend_api_url", "source",
            "images", "policy_gate"} | set(pinned.identity), "PROFILE_BINDING_MISMATCH")
    lineage_fields = {"app_parent_sha", "acceptance_base_sha"} if pinned.version == 2 else set()
    require(set(source_value) == {"version", "kind", "repository", "app_sha", "tree", "baseline_sha",
            "schema", "ci_run_id", "ci_run_number", "acceptance_pr", "acceptance_ci_run_id",
            "acceptance_ci_run_number", "merge_sha", "maintenance_branch", "control_workflow_sha"}
            | set(pinned.identity) | lineage_fields, "PROFILE_BINDING_MISMATCH")
    for record in (value, source_value):
        require(type(record.get("version")) is int and record["version"] == pinned.version,
                "PROFILE_BINDING_MISMATCH")
        require({key: record[key] for key in ("profile", "profile_sha256") if key in record}
                == pinned.identity, "PROFILE_BINDING_MISMATCH")
    require(value.get("release_type") == "HOTFIX_0045" and value.get("repository") == REPO
            and value.get("release_sha") == pinned.app_sha and value.get("alembic_head") == SCHEMA
            and value.get("frontend_api_url") == ops.API_URL
            and type(value.get("build_attempt")) is int and value["build_attempt"] == 1
            and value.get("policy_gate") == "LOCAL_VERIFY_APPROVED_REQUIRED",
            "PROFILE_BINDING_MISMATCH")
    require(source_value.get("kind") == "HOTFIX_0045_SOURCE"
            and source_value.get("repository") == REPO
            and source_value.get("app_sha") == pinned.app_sha
            and source_value.get("tree") == pinned.app_tree
            and source_value.get("baseline_sha") == BASELINE and source_value.get("schema") == SCHEMA
            and type(source_value.get("ci_run_id")) is int
            and source_value["ci_run_id"] == pinned.ci_run
            and type(source_value.get("ci_run_number")) is int
            and source_value["ci_run_number"] == pinned.ci_number
            and isinstance(value.get("build_workflow_sha"), str)
            and SHA.fullmatch(value["build_workflow_sha"])
            and source_value.get("control_workflow_sha") == value["build_workflow_sha"],
            "PROFILE_BINDING_MISMATCH")
    if pinned.version == 2:
        require(source_value.get("app_parent_sha") == pinned.app_parent
                and source_value.get("acceptance_base_sha") == pinned.acceptance_base,
                "PROFILE_BINDING_MISMATCH")


def prepare(build_run_id: int, acceptance_pr: int, output: Path,
            cosign: str = "cosign", *, profile: str = LEGACY_PROFILE) -> dict[str, Any]:
    pinned = get_profile(profile)
    run = trusted_run(build_run_id, "release-images.yml")
    expected = source(acceptance_pr, run["head_sha"], profile=profile)
    recorded = parse(artifact(run, "hotfix-0045-source-" + pinned.app_sha, {"hotfix-source.json"})["hotfix-source.json"])
    require(same_json(recorded, expected), "SOURCE_ARTIFACT_CHANGED")
    images = {}
    for component in ("backend", "frontend"):
        filename = f"hotfix-release-{component}.json"
        record = parse(artifact(run, f"hotfix-0045-release-{component}-{pinned.app_sha}", {filename})[filename])
        require(type(record) is dict and set(record) == {
            "source", "component", "image", "platforms", "frontend_api_url", "build_run_id",
            "build_attempt", "build_workflow_sha"} and same_json(record["source"], expected)
            and record["component"] == component and record["platforms"] == ["linux/amd64", "linux/arm64"]
            and record["frontend_api_url"] == ops.API_URL
            and type(record["build_run_id"]) is int and record["build_run_id"] == build_run_id
            and type(record["build_attempt"]) is int and record["build_attempt"] == 1
            and record["build_workflow_sha"] == run["head_sha"], "BUILD_RECORD_CHANGED")
        images[component] = ops.image_ref(component, record["image"])
        ops.verify_image(component, images[component], pinned.app_sha, cosign)
    ops.require_image_schema(images["backend"], SCHEMA)
    require(source(acceptance_pr, run["head_sha"], profile=profile) == expected, "SOURCE_CHANGED_DURING_VERIFY")
    value = {"version": pinned.version, **pinned.identity,
             "release_type": "HOTFIX_0045", "repository": REPO,
             "release_sha": pinned.app_sha, "build_run_id": build_run_id, "build_attempt": 1,
             "build_workflow_sha": run["head_sha"], "alembic_head": SCHEMA,
             "frontend_api_url": ops.API_URL, "source": expected, "images": images,
             "policy_gate": "LOCAL_VERIFY_APPROVED_REQUIRED"}
    validate_profile_binding(value, profile)
    save_new(output, value)
    return value


def approval_history(run: dict[str, Any]) -> None:
    age = (datetime.now(UTC) - timestamp(run["updated_at"])).total_seconds()
    require(0 <= age <= 3600, "APPROVAL_EXPIRED")
    history = ops.gh(f"actions/runs/{run['id']}/approvals")
    require(type(history) is list, "HUMAN_APPROVAL_MISSING")
    reviews = [item for item in history if type(item) is dict and
               any(type(env) is dict and env.get("name") == "production"
                   for env in item.get("environments", []))]
    require(reviews and all(item.get("state") == "approved"
                           and (item.get("user") or {}).get("login") == OWNER
                           and (item.get("user") or {}).get("type") == "User"
                           and type((item.get("user") or {}).get("id")) is int
                           and item["user"]["id"] == OWNER_ID
                           for item in reviews), "HUMAN_APPROVAL_MISSING")


def verify_approved(approval_run_id: int, output: Path,
                    cosign: str = "cosign", *, profile: str = LEGACY_PROFILE) -> dict[str, Any]:
    pinned = get_profile(profile)
    # Administration reads belong only to local verification, not Actions jobs.
    production_policy()
    maintenance_policy()
    run = trusted_run(approval_run_id, "approve-release.yml")
    ops.accepted(run["head_sha"])
    approval_history(run)
    files = artifact(run, APPROVED_ARTIFACT, {"hotfix-release.json", "hotfix-release.sigstore.json"})
    receipt = parse(files["hotfix-release.json"])
    require(type(receipt) is dict and set(receipt) == {
        "approval_run_id", "approval_attempt", "approval_workflow_sha", "expected_source_release", "release"}
        and type(receipt["approval_run_id"]) is int and receipt["approval_run_id"] == approval_run_id
        and type(receipt["approval_attempt"]) is int and receipt["approval_attempt"] == 1
        and receipt["approval_workflow_sha"] == run["head_sha"]
        and receipt["expected_source_release"] == BASELINE, "APPROVAL_RECEIPT_CHANGED")
    with tempfile.TemporaryDirectory(prefix="iteam-hotfix0045-approved-") as temporary:
        root = Path(temporary)
        manifest_path = root / "hotfix-release.json"
        bundle_path = root / "hotfix-release.sigstore.json"
        manifest_path.write_bytes(files[manifest_path.name])
        bundle_path.write_bytes(files[bundle_path.name])
        ops.command([cosign, "verify-blob", "--bundle", str(bundle_path), "--certificate-identity",
                     f"https://github.com/{REPO}/.github/workflows/approve-release.yml@refs/heads/main",
                     "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com",
                     str(manifest_path)])
        value = receipt["release"]
        require(type(value) is dict and type(value.get("source")) is dict, "INVALID_MANIFEST")
        rebuilt = prepare(positive(value.get("build_run_id")),
                          positive(value["source"].get("acceptance_pr")), root / "rebuilt.json", cosign, profile=profile)
        require(same_json(value, rebuilt), "APPROVED_MANIFEST_CHANGED")
    approval_history(run)
    production_policy()
    maintenance_policy()
    result = {"version": pinned.version, **pinned.identity,
              "result_type": "VERIFIED_HOTFIX_0045_RELEASE", "app_sha": pinned.app_sha,
              "expected_source_release": BASELINE, "schema": SCHEMA,
              "approval_run_id": approval_run_id, "approval_workflow_sha": run["head_sha"],
              "release": rebuilt, "approval_receipt_sha256": sha256(files["hotfix-release.json"]),
              "activation_authorized": False}
    require(not output.exists() and not output.is_symlink() and output.parent.is_dir(),
            "OUTPUT_MUST_BE_NEW_DIRECTORY")
    output.mkdir(mode=0o700)
    for name, data in files.items():
        fd = os.open(output / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
    save_new(output / "verified-hotfix-0045-release.json", result)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    gate = commands.add_parser("source")
    gate.add_argument("--acceptance-pr", type=int, required=True)
    gate.add_argument("--output", type=Path, required=True)
    build = commands.add_parser("prepare")
    build.add_argument("--acceptance-pr", type=int, required=True)
    build.add_argument("--build-run", type=int, required=True)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--cosign", default="cosign")
    approved = commands.add_parser("verify-approved")
    approved.add_argument("--approval-run", type=int, required=True)
    approved.add_argument("--output", type=Path, required=True)
    approved.add_argument("--cosign", default="cosign")
    for command in (gate, build, approved):
        command.add_argument("--profile", choices=tuple(PROFILES), default=LEGACY_PROFILE)
    args = parser.parse_args(argv)
    try:
        if args.action == "source":
            save_new(args.output, current_source(args.acceptance_pr, profile=args.profile))
        elif args.action == "prepare":
            prepare(args.build_run, args.acceptance_pr, args.output, args.cosign, profile=args.profile)
        else:
            verify_approved(args.approval_run, args.output, args.cosign, profile=args.profile)
    except Exception as error:
        code = str(error) if isinstance(error, ops.ReleaseError) else "HOTFIX0045_INVALID_EVIDENCE"
        print(code if re.fullmatch(r"[A-Z0-9_]+", code) else "HOTFIX0045_INVALID_EVIDENCE")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
