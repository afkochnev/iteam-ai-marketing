"""Prepare a review-only Windows hotfix binding from freshly verified approval.

This never installs a binding, creates activation authority, resolves local Docker
image identities, or alters the legacy exact-b17 Windows rollout. The output has
its own type and filename and is intentionally not accepted by that rollout.
The only accepted trust input is a fresh call to hotfix_0045_release.verify_approved;
a JSON file claiming that verification succeeded is not an input interface.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from hotfix_0045_profiles import BASELINE, LEGACY_PROFILE, PROFILES, SCHEMA, get_profile
from hotfix_0045_release import verify_approved

REPOSITORY = "afkochnev/iteam-ai-marketing"
APPLICATION_SHA = get_profile(LEGACY_PROFILE).app_sha
SOURCE_SHA = BASELINE
BINDING_FILENAME = "hotfix-0045-binding-candidate.json"
VERIFIED_RESULT_FILENAME = "binding-verifier-result.json"
SHA = re.compile(r"[0-9a-f]{40}\Z")
SHA256 = re.compile(r"sha256:[0-9a-f]{64}\Z")
VERIFIED_FIELDS = {
    "version", "result_type", "app_sha", "expected_source_release", "schema",
    "approval_run_id", "approval_workflow_sha", "release",
    "approval_receipt_sha256", "activation_authorized",
}


class BindingPreparationError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def require(value: object, code: str) -> None:
    if not value:
        raise BindingPreparationError(code)


def _selected_profile(name: str):
    require(type(name) is str and name in PROFILES, "HOTFIX_BINDING_PROFILE_INVALID")
    return get_profile(name)


def _profile_identity(value: Any, selected: Any) -> None:
    identity = selected.identity
    require(type(value) is dict and type(value.get("version")) is int
            and value["version"] == selected.version
            and set(value).intersection({"profile", "profile_sha256"}) == set(identity)
            and all(value[key] == expected for key, expected in identity.items()),
            "HOTFIX_BINDING_PROFILE_MISMATCH")


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def encoded(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2) + "\n").encode()


def canonical_hash(value: object) -> str:
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                             separators=(",", ":")).encode())


def _new_output(path: Path) -> Path:
    path = path.absolute()
    require(path.parent.is_dir() and path.parent.resolve() == path.parent,
            "HOTFIX_BINDING_OUTPUT_PARENT_UNSAFE")
    require(not path.exists() and not path.is_symlink(), "HOTFIX_BINDING_OUTPUT_EXISTS")
    require(not {"windows", "private", ".git"}.intersection(p.casefold() for p in path.parts),
            "HOTFIX_BINDING_LIVE_PATH_FORBIDDEN")
    require(path.name.casefold() not in {"release-binding.json", "ai-production-package.json"},
            "HOTFIX_BINDING_LEGACY_FILENAME_FORBIDDEN")
    path.mkdir(mode=0o700)
    return path


def _proof_bytes(directory: Path, filename: str) -> bytes:
    path = directory / filename
    require(path.is_file() and not path.is_symlink()
            and path.resolve().parent == directory.resolve(), "HOTFIX_BINDING_PROOF_UNSAFE")
    require(path.stat().st_size <= 10 * 1024 * 1024, "HOTFIX_BINDING_PROOF_TOO_LARGE")
    return path.read_bytes()


def _validated_images(verified: dict[str, Any], approval_run_id: int, *,
                      profile: str = LEGACY_PROFILE) -> dict[str, str]:
    selected = _selected_profile(profile)
    require(type(verified) is dict and set(verified) == VERIFIED_FIELDS | set(selected.identity),
            "HOTFIX_BINDING_VERIFIED_RESULT_INVALID")
    _profile_identity(verified, selected)
    require(verified["result_type"] == "VERIFIED_HOTFIX_0045_RELEASE",
            "HOTFIX_BINDING_VERIFIED_RESULT_INVALID")
    require(verified["app_sha"] == selected.app_sha
            and verified["expected_source_release"] == SOURCE_SHA
            and verified["schema"] == SCHEMA, "HOTFIX_BINDING_SOURCE_MISMATCH")
    require(type(verified["approval_run_id"]) is int
            and verified["approval_run_id"] == approval_run_id,
            "HOTFIX_BINDING_APPROVAL_MISMATCH")
    require(verified["activation_authorized"] is False, "HOTFIX_BINDING_AUTHORITY_FORBIDDEN")
    control = verified["approval_workflow_sha"]
    require(isinstance(control, str) and SHA.fullmatch(control)
            and control != selected.app_sha, "HOTFIX_BINDING_CONTROL_IDENTITY_INVALID")
    receipt_hash = verified["approval_receipt_sha256"]
    require(isinstance(receipt_hash, str) and SHA256.fullmatch(receipt_hash),
            "HOTFIX_BINDING_RECEIPT_HASH_INVALID")
    release = verified["release"]
    require(type(release) is dict, "HOTFIX_BINDING_MANIFEST_INVALID")
    _profile_identity(release, selected)
    if profile != LEGACY_PROFILE:
        require(release.get("release_sha") == selected.app_sha,
                "HOTFIX_BINDING_SOURCE_MISMATCH")
        _profile_identity(release.get("source"), selected)
        require(release["source"].get("app_sha") == selected.app_sha,
                "HOTFIX_BINDING_SOURCE_MISMATCH")
    images = release.get("images")
    require(type(images) is dict and set(images) == {"backend", "frontend"},
            "HOTFIX_BINDING_BOTH_COMPONENTS_REQUIRED")
    for component, reference in images.items():
        require(isinstance(reference, str) and re.fullmatch(
            re.escape(f"ghcr.io/{REPOSITORY}-{component}@") + r"sha256:[0-9a-f]{64}",
            reference), "HOTFIX_BINDING_IMMUTABLE_IMAGE_REQUIRED")
    return dict(images)


def prepare_binding(approval_run_id: int, output: Path, cosign: str = "cosign", *,
                    profile: str = LEGACY_PROFILE) -> dict[str, Any]:
    """Reverify signed evidence, then write a non-installable candidate directory.

    Partial evidence is retained on failure. Reusing an output directory is
    forbidden; preparation does not imply future deployment eligibility.
    """
    require(type(approval_run_id) is int and approval_run_id > 0,
            "HOTFIX_BINDING_APPROVAL_RUN_INVALID")
    selected = _selected_profile(profile)
    directory = _new_output(output)
    verification = directory / "verified-approval"
    if profile == LEGACY_PROFILE:
        verified = verify_approved(approval_run_id, verification, cosign)
    else:
        verified = verify_approved(approval_run_id, verification, cosign, profile=profile)
    images = _validated_images(verified, approval_run_id, profile=profile)
    receipt_bytes = _proof_bytes(verification, "hotfix-release.json")
    require(sha256(receipt_bytes) == verified["approval_receipt_sha256"],
            "HOTFIX_BINDING_RECEIPT_BYTES_CHANGED")
    try:
        receipt = json.loads(receipt_bytes)
    except (ValueError, UnicodeDecodeError):
        raise BindingPreparationError("HOTFIX_BINDING_RECEIPT_INVALID") from None
    require(type(receipt) is dict and receipt.get("release") == verified["release"],
            "HOTFIX_BINDING_MANIFEST_RECEIPT_MISMATCH")
    bundle_bytes = _proof_bytes(verification, "hotfix-release.sigstore.json")
    try:
        require(type(json.loads(bundle_bytes)) is dict, "HOTFIX_BINDING_BUNDLE_INVALID")
    except (ValueError, UnicodeDecodeError):
        raise BindingPreparationError("HOTFIX_BINDING_BUNDLE_INVALID") from None
    verified_bytes = encoded(verified)
    with (directory / VERIFIED_RESULT_FILENAME).open("xb") as stream:
        stream.write(verified_bytes)
    candidate: dict[str, Any] = {
        "version": selected.version,
        **selected.identity,
        "binding_type": "HOTFIX_0045_WINDOWS_BINDING_REVIEW",
        "status": "PREPARED_FOR_REVIEW_NOT_ADMITTED",
        "repository": REPOSITORY,
        "expected_source_release_sha": SOURCE_SHA,
        "target_application_sha": selected.app_sha,
        "source_schema": SCHEMA,
        "target_schema": SCHEMA,
        "schema_migration_required": False,
        "release_manifest_sha256": canonical_hash(verified["release"]),
        "approval": {
            "run_id": approval_run_id,
            "workflow_sha": verified["approval_workflow_sha"],
            "receipt_path": "verified-approval/hotfix-release.json",
            "receipt_sha256": verified["approval_receipt_sha256"],
            "signature_bundle_path": "verified-approval/hotfix-release.sigstore.json",
            "signature_bundle_sha256": sha256(bundle_bytes),
            "verified_result_path": VERIFIED_RESULT_FILENAME,
            "verified_result_sha256": sha256(verified_bytes),
        },
        "components": {name: {"subject_ref": reference}
                       for name, reference in images.items()},
        "required_frontend_runtime_metadata": {
            "BUILD_SHA": selected.app_sha, "NEXT_PUBLIC_BUILD_SHA": selected.app_sha,
        },
        "compatibility": {
            "legacy_exact_b17_windows_binding_accepted": False,
            "separately_reviewed_windows_adapter_required": True,
            "local_image_mapping_verified": False,
            "current_runtime_observed": False,
        },
        "authority": {
            "binding_signed": False,
            "admission_authorized": False,
            "ready_for_deployment": False,
            "working_binding_modified": False,
            "deploy": False,
            "migration": False,
        },
    }
    with (directory / BINDING_FILENAME).open("xb") as stream:
        stream.write(encoded(candidate))
    return candidate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", allow_abbrev=False)
    prepare.add_argument("--approval-run", type=int, required=True)
    prepare.add_argument("--output", type=Path, required=True)
    prepare.add_argument("--cosign", default="cosign")
    prepare.add_argument("--profile", choices=tuple(PROFILES), default=LEGACY_PROFILE)
    args = parser.parse_args(argv)
    try:
        result = prepare_binding(args.approval_run, args.output, args.cosign, profile=args.profile)
        print(json.dumps({"status": result["status"], "output": str(args.output),
                          "admission_authorized": False, "working_changes": 0}))
        return 0
    except Exception as error:
        code = getattr(error, "code", None)
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9_]{1,100}", code):
            code = "HOTFIX_BINDING_PREPARATION_FAILED"
        print(json.dumps({"status": "FAIL_PARTIAL_EVIDENCE_RETAINED", "error_code": code,
                          "admission_authorized": False, "working_changes": 0}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
