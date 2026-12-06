"""Pinned, immutable 0045 release profiles; no external I/O or arbitrary refs."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from types import MappingProxyType

REPO = "afkochnev/iteam-ai-marketing"
BASELINE = "b17f629fcb3d354b2c41ef137db4a434ddfec90f"
SCHEMA = "20261203_0045"
MAINTENANCE = "release/0045"
CHECKS = frozenset({"backend", "frontend", "runtime-admission", "migration-activation", "release-tools"})
LEGACY_PROFILE = "cta-e8-v1"
DIAGNOSTIC_PROFILE = "cta-diag-0515-v2"


@dataclass(frozen=True)
class ReleaseProfile:
    name: str
    version: int
    app_sha: str
    app_tree: str
    app_parent: str
    acceptance_base: str
    ci_run: int
    ci_number: int
    ci_branch: str

    @property
    def identity(self) -> dict[str, str]:
        # V1 bytes and receipt fields remain unchanged. V2 binds the whole fixed
        # profile, including ancestry, runtime baseline and first-attempt gates.
        if self.name == LEGACY_PROFILE:
            return {}
        payload = {**asdict(self), "repository": REPO, "runtime_baseline": BASELINE,
                   "schema": SCHEMA, "maintenance_branch": MAINTENANCE,
                   "required_attempt": 1, "required_checks": sorted(CHECKS)}
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return {"profile": self.name, "profile_sha256": "sha256:" + hashlib.sha256(raw).hexdigest()}


PROFILES = MappingProxyType({
    LEGACY_PROFILE: ReleaseProfile(
        LEGACY_PROFILE, 1, "e8b5517ec75cfa059f638f3ee2dadaed361d16c4",
        "030b8d5f3f244cf88b05b1478e7d60db85419225", BASELINE, BASELINE,
        47565120289, 893, "codex/hotfix-0045-cta-17553-e8b5517"),
    DIAGNOSTIC_PROFILE: ReleaseProfile(
        DIAGNOSTIC_PROFILE, 2, "0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9",
        "12f531965e6902d0c08c33b2853a3fb2f7ca5252",
        "e8b5517ec75cfa059f638f3ee2dadaed361d16c4",
        "af4a7e507884cce6da5de1f20f77452b023da74c",
        47581875538, 900, "infra/ci899-safe-diagnostics"),
})


def get_profile(name: str = LEGACY_PROFILE) -> ReleaseProfile:
    if type(name) is not str or name not in PROFILES:
        raise ValueError("HOTFIX0045_UNKNOWN_PROFILE")
    return PROFILES[name]
