"""Root-run read-only localhost ingress for an exact nonce-owned internal Docker API.

No shell, arbitrary upstream, credential file or external Docker network. Headers
and bodies travel only through RAM/stdin and are never included in diagnostics.
Importing this module performs no Docker, HTTP or filesystem mutation.
"""

import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
from urllib.parse import unquote, urlsplit

UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
HOP_HEADERS = {
    "connection",
    "transfer-encoding",
    "content-length",
    "host",
    "proxy-connection",
    "keep-alive",
    "upgrade",
}
FORWARD_CODE = """import base64,http.client,json,sys
d=json.loads(sys.stdin.buffer.read(200001))
c=http.client.HTTPConnection('127.0.0.1',8000,timeout=20)
c.request(d['method'],d['path'],body=base64.b64decode(d['body'],validate=True),headers=d['headers'])
r=c.getresponse();body=r.read(4000001)
assert len(body)<=4000000
print(json.dumps({'status':r.status,'headers':r.getheaders(),'body':base64.b64encode(body).decode()}))
c.close()
"""


class ReadFence:
    def __init__(self, campaign_id: str):
        if not re.fullmatch(UUID, campaign_id):
            raise RuntimeError("EXACT_CAMPAIGN_REQUIRED")
        self.login_attempts = 0
        self.login_lock = threading.Lock()
        self.reads = [
            re.compile(r"^/health(?:/ready)?$"),
            re.compile(r"^/api/v1/auth/(?:me|capabilities)$"),
            re.compile(
                r"^/api/v1/(?:campaigns|tasks|content|approvals|activities|agents|agent-runs|knowledge-packs|distribution-workspace)$"
            ),
            re.compile(
                r"^/api/v1/(?:system/(?:status|runtime)|dashboard/optimization|knowledge/(?:store|sources|items)|publications/delivery-status)$"
            ),
            re.compile(
                rf"^/api/v1/campaigns/{campaign_id}(?:/(?:workspace|feedback|feedback-analysis|performance-analysis|publication-plans|performance|performance/wordpress|kpis|experiments|optimization-proposals|hypotheses|studio/assets|website-inventory|website-preparations|website-site-snapshots))?$"
            ),
            re.compile(rf"^/api/v1/publications/campaign/{campaign_id}(?:/calendar)?$"),
            re.compile(rf"^/api/v1/publications/{UUID}(?:/metrics)?$"),
            re.compile(rf"^/api/v1/content/{UUID}(?:/versions)?$"),
            re.compile(
                rf"^/api/v1/(?:tasks|agents|agent-runs|experiments|feedback-analysis|publication-plans|optimization-proposals)/{UUID}$"
            ),
        ]

    def allows(
        self, method: str, raw_path: str, length: int, *, consume: bool = True
    ) -> bool:
        if not isinstance(raw_path, str) or re.search(r"[\x00-\x20\x7f\\]", raw_path):
            return False
        if type(length) is not int or not 0 <= length <= 16384:
            return False
        try:
            parsed = urlsplit(raw_path)
            decoded = unquote(parsed.path, errors="strict")
        except ValueError:
            return False
        if (
            parsed.scheme
            or parsed.netloc
            or parsed.fragment
            or not raw_path.startswith("/")
            or decoded != parsed.path
            or "/../" in parsed.path
            or "/./" in parsed.path
        ):
            return False
        if parsed.path == "/api/v1/auth/login":
            with self.login_lock:
                if (
                    parsed.query
                    or self.login_attempts >= 5
                    or method not in {"POST", "OPTIONS"}
                ):
                    return False
                if consume and method == "POST":
                    self.login_attempts += 1
                return True
        return method in {"GET", "HEAD", "OPTIONS"} and any(
            pattern.fullmatch(parsed.path) for pattern in self.reads
        )


def docker_json(arguments: list[str]) -> dict:
    process = subprocess.run(
        ["docker", "--context", "desktop-linux", *arguments],
        capture_output=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if process.returncode:
        raise RuntimeError("OWNED_DOCKER_INSPECTION_FAILED")
    try:
        return json.loads(process.stdout)
    except (ValueError, TypeError):
        raise RuntimeError("OWNED_DOCKER_INSPECTION_INVALID") from None


def validate_owned(config, *, inspect=docker_json):
    """Inspect projected metadata only: never request Config.Env or private bindings."""
    container_format = '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},"labels":{{json .Config.Labels}},"networks":{{json .NetworkSettings.Networks}},"running":{{json .State.Running}},"mounts":{{json .Mounts}}}'
    container = inspect(["inspect", "--format", container_format, config.container_id])
    network = inspect(
        [
            "network",
            "inspect",
            "--format",
            '{"id":{{json .Id}},"internal":{{json .Internal}},"labels":{{json .Labels}}}',
            config.network_id,
        ]
    )
    image = inspect(
        [
            "image",
            "inspect",
            "--format",
            '{"id":{{json .Id}},"labels":{{json .Config.Labels}}}',
            config.image_id,
        ]
    )
    expected_label = "iteam.wcm-b.nonce"
    networks = container.get("networks") or {}
    if (
        container.get("id") != config.container_id
        or container.get("image") != config.image_id
        or container.get("name") != "/wcm-b-api-" + config.nonce[:12]
        or not container.get("running")
        or container.get("mounts")
        or (container.get("labels") or {}).get(expected_label) != config.nonce
        or {value.get("NetworkID") for value in networks.values()}
        != {config.network_id}
        or network.get("id") != config.network_id
        or network.get("internal") is not True
        or (network.get("labels") or {}).get(expected_label) != config.nonce
        or image.get("id") != config.image_id
        or (image.get("labels") or {}).get(expected_label) != config.nonce
        or (image.get("labels") or {}).get("iteam.wcm-b.source") != config.source_digest
    ):
        raise RuntimeError("EXACT_INTERNAL_NONCE_OWNERSHIP_REQUIRED")


def forward(
    config, method: str, path: str, headers: dict[str, str], body: bytes
) -> dict:
    validate_owned(config)
    packet = json.dumps(
        {
            "method": method,
            "path": path,
            "headers": {
                key: value
                for key, value in headers.items()
                if key.lower() not in HOP_HEADERS
            },
            "body": base64.b64encode(body).decode(),
        }
    ).encode()
    if len(packet) > 200000:
        raise RuntimeError("BOUNDED_REQUEST_REQUIRED")
    process = subprocess.run(
        [
            "docker",
            "--context",
            "desktop-linux",
            "exec",
            "-i",
            config.container_id,
            "python",
            "-B",
            "-c",
            FORWARD_CODE,
        ],
        input=packet,
        capture_output=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if process.returncode:
        raise RuntimeError("ISOLATED_INGRESS_TRANSPORT_FAILED")
    response = json.loads(process.stdout)
    if type(response.get("status")) is not int or not 100 <= response["status"] <= 599:
        raise RuntimeError("ISOLATED_INGRESS_RESPONSE_INVALID")
    return response


def main():
    parser = argparse.ArgumentParser()
    for name in (
        "container-id",
        "network-id",
        "image-id",
        "nonce",
        "source-digest",
        "source-sha",
        "campaign-id",
    ):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    config = parser.parse_args()
    if (
        not all(
            re.fullmatch(r"[0-9a-f]{64}", value)
            for value in (config.container_id, config.network_id, config.source_digest)
        )
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", config.image_id)
        or not re.fullmatch(r"[0-9a-f]{32}", config.nonce)
        or not re.fullmatch(r"[0-9a-f]{40}", config.source_sha)
        or not 1024 <= config.port <= 65535
        or config.port in {3000, 8000}
    ):
        raise RuntimeError("EXACT_NONWORKING_OWNED_INGRESS_SCOPE_REQUIRED")
    fence = ReadFence(config.campaign_id)
    probe = forward(config, "GET", "/health", {}, b"")
    if (
        probe["status"] != 200
        or json.loads(base64.b64decode(probe["body"]))["build_sha"] != config.source_sha
    ):
        raise RuntimeError("EXACT_API_BUILD_REQUIRED")
    config.output.mkdir()  # Fresh attempt; preserve previous evidence/failures.
    counts = {"requests": 0, "denied": 0, "transport_errors": 0}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def dispatch(self):
            counts["requests"] += 1
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not fence.allows(self.command, self.path, length):
                counts["denied"] += 1
                self.send_error(403, "Scoped read-only lab ingress")
                self.close_connection = True
                return
            try:
                response = forward(
                    config,
                    self.command,
                    self.path,
                    dict(self.headers),
                    self.rfile.read(length),
                )
                body = base64.b64decode(response["body"], validate=True)
                self.send_response(response["status"])
                for key, value in response["headers"]:
                    if key.lower() not in HOP_HEADERS:
                        self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                counts["transport_errors"] += 1
                self.send_error(502, "Isolated lab ingress unavailable")
            self.close_connection = True

        do_GET = do_HEAD = do_OPTIONS = do_POST = do_PUT = do_PATCH = do_DELETE = (
            do_CONNECT
        ) = do_TRACE = dispatch

    server = ThreadingHTTPServer(("127.0.0.1", config.port), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    metadata = {
        "status": "RUNNING_OWNED_READONLY_LOOPBACK_INGRESS",
        "source_sha": config.source_sha,
        "source_digest": config.source_digest,
        "api_container_id": config.container_id,
        "bind": "127.0.0.1:" + str(config.port),
        "headers_or_bodies_saved": False,
        "external_docker_networks_created": 0,
    }
    (config.output / "started.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print(
        json.dumps(
            {"status": metadata["status"], "headers_or_credentials_logged": False}
        ),
        flush=True,
    )
    try:
        for line in sys.stdin:
            if line.strip() == '{"command":"close"}':
                break
            print(json.dumps({"status": "UNKNOWN_COMMAND_REJECTED"}), flush=True)
    finally:
        server.shutdown()
        server.server_close()
        metadata.update(status="STOPPED_OWNED_LOOPBACK_INGRESS", request_counts=counts)
        (config.output / "closed.json").write_text(
            json.dumps(metadata, indent=2) + "\n"
        )
        print(
            json.dumps({"status": metadata["status"], "request_counts": counts}),
            flush=True,
        )


if __name__ == "__main__":
    main()
