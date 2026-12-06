"""Frozen Redis read-only observer literal; importing this file executes no observer.

AST-extracted from the reviewed public windows_0045_rollout.py QUEUE_OBSERVER.
"""

QUEUE_OBSERVER = r'''
"""Bounded complete Redis metadata discovery. Every Redis operation is a read."""

import hashlib
import json
import math
import os
import time

from redis import Redis

HISTORICAL = {"ai", "ai_control", "ai_live_test", "metrics"}
ACTIVE = {
    "ai_execution",
    "ai_orchestration",
    "ai_isolated",
    "publication",
    "publication_control",
    "provider_metrics",
    "marketing_experiments",
    "user_posts",
    "studio_wordpress",
    "unrouted",
    "celery",
}
MAX_UNIQUE = 100000
MAX_RETURNED = 250000
MAX_CALLS = 512
MAX_BATCH = 4000
MAX_KEY_BYTES = 16 * 1024 * 1024
MAX_METADATA_BYTES = 8 * 1024 * 1024
MAX_MESSAGE_BYTES = 64 * 1024 * 1024
DEADLINE_SECONDS = 30


class ObservationError(Exception):
    pass


def need(value, code):
    if not value:
        raise ObservationError(code)


def observe():
    started = time.monotonic()
    deadline = started + DEADLINE_SECONDS

    def bounded():
        need(time.monotonic() < deadline, "QUEUE_OBSERVER_DEADLINE_EXCEEDED")

    queues = {}
    total_message_bytes = 0
    historical_consumer = False
    unknown = []
    unacked = []
    observations = []
    known = {
        (q if p == 0 else q + "\x06\x16" + str(p)).encode()
        for q in HISTORICAL | ACTIVE
        for p in (0, 3, 6, 9)
    }
    metrics = {
        "scan_calls": 0,
        "returned_keys": 0,
        "unique_keys": 0,
        "duplicate_keys": 0,
        "type_pipeline_batches": 0,
        "metadata_pipeline_batches": 0,
        "max_unique_keys": MAX_UNIQUE,
        "cursor_complete": False,
    }
    with Redis.from_url(
        os.environ["REDIS_URL"], socket_connect_timeout=3, socket_timeout=5
    ) as r:
        for name in sorted(HISTORICAL | ACTIVE):
            digest = hashlib.sha256()
            count = 0
            for priority in (0, 3, 6, 9):
                bounded()
                key = (
                    name if priority == 0 else name + "\x06\x16" + str(priority)
                ).encode()
                need(
                    r.type(key) in (b"none", b"list"),
                    "QUEUE_OBSERVER_QUEUE_TYPE_INVALID",
                )
                length = r.llen(key)
                need(
                    type(length) is int and 0 <= length <= 1000,
                    "QUEUE_OBSERVER_QUEUE_LENGTH_BOUND",
                )
                digest.update(key)
                read = 0
                for offset in range(0, length, 16):
                    bounded()
                    values = r.lrange(key, offset, min(length - 1, offset + 15))
                    need(
                        len(values) == min(16, length - offset),
                        "QUEUE_OBSERVER_QUEUE_CHANGED",
                    )
                    for value in values:
                        total_message_bytes += len(value)
                        need(
                            len(value) <= 2 * 1024 * 1024
                            and total_message_bytes <= MAX_MESSAGE_BYTES,
                            "QUEUE_OBSERVER_MESSAGE_BYTES_BOUND",
                        )
                        digest.update(len(value).to_bytes(8, "big"))
                        digest.update(value)
                        read += 1
                        count += 1
                need(read == length == r.llen(key), "QUEUE_OBSERVER_QUEUE_CHANGED")
            queues[name] = {"count": count, "sha256": digest.hexdigest()}
        cursor = 0
        seen = set()
        key_bytes = metadata_bytes = runtime_keys = 0
        while True:
            bounded()
            metrics["scan_calls"] += 1
            need(
                metrics["scan_calls"] <= MAX_CALLS,
                "QUEUE_OBSERVER_SCAN_ITERATION_BOUND",
            )
            cursor, keys = r.scan(cursor=cursor, count=1000)
            need(
                type(cursor) is int and cursor >= 0 and isinstance(keys, (list, tuple)),
                "QUEUE_OBSERVER_SCAN_RESPONSE_INVALID",
            )
            need(len(keys) <= MAX_BATCH, "QUEUE_OBSERVER_SCAN_BATCH_BOUND")
            metrics["returned_keys"] += len(keys)
            need(
                metrics["returned_keys"] <= MAX_RETURNED,
                "QUEUE_OBSERVER_SCAN_RETURNED_BOUND",
            )
            fresh = []
            for key in keys:
                need(
                    isinstance(key, bytes) and len(key) <= 4096,
                    "QUEUE_OBSERVER_KEY_LENGTH_BOUND",
                )
                if key in seen:
                    metrics["duplicate_keys"] += 1
                    continue
                seen.add(key)
                fresh.append(key)
                key_bytes += len(key)
                need(len(seen) <= MAX_UNIQUE, "QUEUE_OBSERVER_SCAN_UNIQUE_BOUND")
                need(key_bytes <= MAX_KEY_BYTES, "QUEUE_OBSERVER_KEY_BYTES_BOUND")
            metrics["unique_keys"] = len(seen)
            # Inspect every unique key's TYPE, including celery-task-meta-*.
            # Prefix-based skipping could hide an unknown queue under that name.
            if fresh:
                bounded()
                with r.pipeline(transaction=False) as pipe:
                    for key in fresh:
                        pipe.type(key)
                    types = pipe.execute()
                metrics["type_pipeline_batches"] += 1
                need(len(types) == len(fresh), "QUEUE_OBSERVER_TYPE_RESPONSE_INVALID")
                requests = []
                with r.pipeline(transaction=False) as pipe:
                    for key, typ in zip(fresh, types):
                        need(
                            isinstance(typ, bytes),
                            "QUEUE_OBSERVER_TYPE_RESPONSE_INVALID",
                        )
                        if typ == b"list" and key not in known:
                            # Redis has no persistent empty list. Even if it is
                            # deleted during the next read, the observed unknown
                            # list is not silently discarded.
                            pipe.llen(key)
                            requests.append(("unknown", key))
                        if b"unacked" in key and typ in (b"hash", b"zset"):
                            (pipe.hlen if typ == b"hash" else pipe.zcard)(key)
                            requests.append(("unacked", key))
                        if b"iteam:runtime:v1:" in key and typ == b"zset":
                            runtime_keys += 1
                            need(
                                runtime_keys <= 128,
                                "QUEUE_OBSERVER_HEARTBEAT_KEYS_BOUND",
                            )
                            pipe.zrange(key, 0, 100, withscores=True)
                            requests.append(("heartbeat", key))
                    bounded()
                    results = pipe.execute() if requests else []
                if requests:
                    metrics["metadata_pipeline_batches"] += 1
                need(
                    len(results) == len(requests),
                    "QUEUE_OBSERVER_METADATA_RESPONSE_INVALID",
                )
                # Refresh Redis TIME AFTER the potentially large discovery walk.
                # A consumer that started while SCAN ran must not look future-dated.
                bounded()
                seconds, micros = r.time()
                now = seconds + micros / 1000000
                for (kind, key), value in zip(requests, results):
                    if kind == "unknown":
                        need(
                            type(value) is int and value >= 0,
                            "QUEUE_OBSERVER_METADATA_RESPONSE_INVALID",
                        )
                        unknown.append(
                            {
                                "key_sha256": hashlib.sha256(key).hexdigest(),
                                "count": value,
                                "observed_list_type": True,
                            }
                        )
                    elif kind == "unacked":
                        need(
                            type(value) is int and value >= 0,
                            "QUEUE_OBSERVER_METADATA_RESPONSE_INVALID",
                        )
                        if value:
                            unacked.append(
                                {
                                    "key_sha256": hashlib.sha256(key).hexdigest(),
                                    "count": value,
                                }
                            )
                    else:
                        need(len(value) <= 100, "QUEUE_OBSERVER_HEARTBEAT_ROWS_BOUND")
                        suffix = key.split(b"iteam:runtime:v1:", 1)[1].split(b":")
                        need(len(suffix) == 2, "QUEUE_OBSERVER_HEARTBEAT_KEY_INVALID")
                        heartbeat_kind, role = (part.decode("ascii") for part in suffix)
                        for member, at in value:
                            metadata_bytes += len(member)
                            need(
                                len(member) <= 65536
                                and metadata_bytes <= MAX_METADATA_BYTES,
                                "QUEUE_OBSERVER_METADATA_BYTES_BOUND",
                            )
                            need(
                                isinstance(at, (int, float)) and math.isfinite(at),
                                "QUEUE_OBSERVER_HEARTBEAT_TIME_INVALID",
                            )
                            need(at <= now, "QUEUE_OBSERVER_FUTURE_HEARTBEAT_TIMESTAMP")
                            if 0 <= now - at <= 60:
                                info = json.loads(member)
                                need(
                                    heartbeat_kind in {"worker", "scheduler"}
                                    and role
                                    in (
                                        {
                                            "ai",
                                            "ai_control",
                                            "publication",
                                            "publication_control",
                                            "metrics",
                                            "marketing_experiments",
                                        }
                                        if heartbeat_kind == "worker"
                                        else {"ai", "publication"}
                                    ),
                                    "QUEUE_OBSERVER_HEARTBEAT_ROLE_INVALID",
                                )
                                need(
                                    isinstance(info, dict)
                                    and isinstance(info.get("queues"), list)
                                    and all(
                                        isinstance(q, str) and bool(q.strip())
                                        for q in info["queues"]
                                    ),
                                    "QUEUE_OBSERVER_HEARTBEAT_SUBSCRIPTION_INVALID",
                                )
                                historical_consumer |= bool(
                                    set(info.get("queues") or []) & HISTORICAL
                                )
                                observations.append(
                                    {
                                        "kind": heartbeat_kind,
                                        "role": role,
                                        "build_sha": info.get("build_sha"),
                                        "queues": info.get("queues"),
                                        "instance_id": info.get("instance_id"),
                                        "observed_at": at,
                                        "age_seconds": now - at,
                                    }
                                )
            bounded()
            if cursor == 0:
                metrics["cursor_complete"] = True
                break
    metrics["elapsed_seconds"] = round(time.monotonic() - started, 6)
    bounded()
    return {
        "status": "PASS",
        "queues": queues,
        "unacked": unacked,
        "unknown_nonempty_lists": unknown,
        "historical_consumer": historical_consumer,
        "observations": observations,
        "discovery": metrics,
    }


try:
    result = observe()
except ObservationError as error:
    result = {"status": "FAIL", "code": str(error), "raw_error_recorded": False}
except Exception as error:
    result = {
        "status": "FAIL",
        "code": "QUEUE_OBSERVER_REDIS_READ_FAILED",
        "error_type": type(error).__name__,
        "raw_error_recorded": False,
    }
print(json.dumps(result))
'''
