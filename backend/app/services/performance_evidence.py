"""Application-owned immutable evidence identity, independent of analysis context."""

import hashlib
import json
from typing import Any


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def evidence_fingerprint(snapshot: dict[str, Any]) -> str:
    identity = {
        "campaign_id": str(snapshot["campaign_id"]),
        "publication_metrics_snapshot_ids": sorted(
            set(
                snapshot.get(
                    "publication_metrics_snapshot_ids", snapshot.get("metrics_snapshot_ids", [])
                )
            )
        ),
        "marketing_feedback_ids": sorted(
            set(snapshot.get("marketing_feedback_ids", snapshot.get("feedback_ids", [])))
        ),
    }
    # A completed experiment is new immutable outcome evidence, even when it
    # evaluated snapshots already seen by the preceding analysis. Preserve the
    # identity of legacy snapshots and campaigns with no completed experiments.
    if snapshot.get("completed_experiment_ids"):
        identity["completed_experiment_ids"] = sorted(set(snapshot["completed_experiment_ids"]))
    return hashlib.sha256(canonical_json(identity).encode("utf-8")).hexdigest()
