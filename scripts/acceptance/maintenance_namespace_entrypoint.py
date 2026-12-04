"""Own two exact child handles: fixed WordPress transport and one selected lab process."""

import argparse
import hashlib
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from maintenance_lab_common import guard


def run(mode, extra):
    guard(credentials=mode != "api")
    transport = Path("/fixture/loopback-forwarder.py")
    expected = os.environ.get("MAINTENANCE_LAB_FORWARDER_SHA256", "")
    if (
        len(expected) != 64
        or hashlib.sha256(transport.read_bytes()).hexdigest() != expected
    ):
        raise RuntimeError("EXACT_REVIEWED_FORWARDER_REQUIRED")
    try:
        with socket.create_connection(("127.0.0.1", 18148), timeout=0.2):
            raise RuntimeError("FRESH_NAMESPACE_PORT_REQUIRED")
    except ConnectionRefusedError:
        pass
    role = "api" if mode == "api" else "wordpress_worker"
    forwarder = subprocess.Popen([sys.executable, "-B", str(transport), "--role", role])
    child = None
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if forwarder.poll() is not None:
                raise RuntimeError("OWNED_FORWARDER_EXITED")
            try:
                with socket.create_connection(("127.0.0.1", 18148), timeout=0.2):
                    break
            except ConnectionRefusedError:
                time.sleep(0.05)
        else:
            raise RuntimeError("OWNED_FORWARDER_READINESS_DEADLINE")
        command = (
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "0.0.0.0",
                "--port",
                "8000",
                "--no-access-log",
            ]
            if mode == "api"
            else [
                sys.executable,
                "-B",
                "/app/scripts/acceptance/"
                + (
                    "seed_wcm_maintenance_browser.py"
                    if mode == "seed"
                    else "run_wcm_maintenance_worker.py"
                ),
                *extra,
            ]
        )
        child = subprocess.Popen(command)
        while child.poll() is None:
            if forwarder.poll() is not None:
                raise RuntimeError("OWNED_FORWARDER_EXITED")
            time.sleep(0.1)
        return child.returncode
    finally:
        for process in (child, forwarder):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["api", "seed", "worker"])
    arguments, extra = parser.parse_known_args()
    if arguments.mode == "api" and extra or arguments.mode == "seed" and extra:
        raise SystemExit("EXACT_LAB_COMMAND_REQUIRED")
    raise SystemExit(run(arguments.mode, extra))
