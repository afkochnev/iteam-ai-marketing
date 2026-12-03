"""Run real-API browser acceptance only on the ephemeral GitHub Ubuntu runner.

PostgreSQL/Redis are workflow services on dedicated CI ports. No Docker socket,
production URL, model key or publication credentials are supplied to this job.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / ".browser-e2e-artifacts"


def wait_http(port: int, path: str) -> None:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        connection = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            response.read(1024)
            if response.status == 200:
                return
        except OSError:
            pass
        finally:
            connection.close()
        time.sleep(0.5)
    raise RuntimeError(f"CI_SERVICE_NOT_READY_{port}")


def main() -> int:
    if os.environ.get("GITHUB_ACTIONS") != "true" or sys.platform != "linux":
        raise RuntimeError("EPHEMERAL_GITHUB_UBUNTU_RUNNER_REQUIRED")
    if OUTPUT.exists():
        raise RuntimeError("FRESH_BROWSER_CI_ARTIFACT_DIRECTORY_REQUIRED")
    OUTPUT.mkdir(mode=0o700)
    password = secrets.token_urlsafe(36)
    # GitHub masks this value if an unexpected child-process message contains it.
    print(f"::add-mask::{password}", flush=True)
    environment = dict(os.environ)
    environment.update(
        {
            "APP_ENV": "development",
            "RUNTIME_ADMISSION_MODE": "active",
            "ITEAM_BROWSER_CI_DISPOSABLE": "1",
            "AI_AUTOMATION_ENABLED": "false",
            "DATABASE_URL": "postgresql+asyncpg://browser_ci:browser-ci-only-ephemeral@127.0.0.1:15434/iteam_browser_ci",
            "REDIS_URL": "redis://127.0.0.1:16384/1",
            "PYTHONPATH": str(ROOT / "backend"),
            "APP_SECRET": secrets.token_hex(32),
            "JWT_SECRET": secrets.token_hex(32),
            "FRONTEND_URL": "http://localhost:13004",
            "COOKIE_SECURE": "false",
            "OPENAI_API_KEY": "",
            "OPENAI_VECTOR_STORE_ID": "",
            "OPENAI_DEFAULT_MODEL": "deterministic-browser-ci-no-model",
            "ITEAM_E2E_ISOLATED": "1",
            "ITEAM_E2E_EMAIL": "browser-ci@example.com",
            "ITEAM_E2E_PASSWORD": password,
            "ITEAM_E2E_FRONTEND_URL": "http://localhost:13004",
            "ITEAM_E2E_API_URL": "http://localhost:18004/api/v1",
            "NEXT_PUBLIC_API_URL": "http://localhost:18004/api/v1",
            "ITEAM_E2E_OUTPUT": str(OUTPUT / "results"),
            "ITEAM_E2E_CANDIDATE_SHA": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
            ).strip(),
            "WORKER_ROLE": "",
            "SCHEDULER_ROLE": "",
        }
    )
    for key in (
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_TARGET_CHAT_ID",
        "VK_ACCESS_TOKEN",
        "VK_CREDENTIALS_FILE",
        "VK_CLIENT_ID",
        "VK_EXPECTED_USER_ID",
        "VK_OWNER_ID",
        "VK_METRICS_ACCESS_TOKEN",
        "VK_METRICS_OWNER_ID",
        "TELEGRAM_METRICS_API_ID",
        "TELEGRAM_METRICS_API_HASH",
        "TELEGRAM_METRICS_SESSION",
        "TELEGRAM_METRICS_PEER",
        "TELEGRAM_METRICS_CHAT_ID",
        "STUDIO_WORDPRESS_URL",
        "STUDIO_WORDPRESS_CREDENTIALS_FILE",
        "STUDIO_WORDPRESS_PRODUCTION_CREDENTIALS_FILE",
    ):
        environment[key] = ""
    # This optional integer has no empty-string normalizer; absence means None.
    environment.pop("STUDIO_WORDPRESS_AUTHOR_ID", None)
    for key in (
        "TELEGRAM_PUBLISHING_ENABLED",
        "VK_PUBLISHING_ENABLED",
        "METRICS_SYNC_ENABLED",
        "TELEGRAM_METRICS_ENABLED",
        "VK_METRICS_ENABLED",
        "STUDIO_WORDPRESS_PRODUCTION_ENABLED",
        "STUDIO_WEBSITE_SANDBOX_ENABLED",
    ):
        environment[key] = "false"
    environment.pop("ITEAM_E2E_STORAGE_STATE", None)
    processes: list[subprocess.Popen] = []
    handles = []
    summary = {
        "status": "FAIL",
        "fixture_type": "DETERMINISTIC_CI_NOT_REAL_MODEL",
        "normal_ui_authentication": True,
        "model_requests": 0,
        "external_publications": 0,
        "production_urls_used": False,
        "source_sha": environment["ITEAM_E2E_CANDIDATE_SHA"],
    }

    def safe_text(value: str) -> str:
        for key in ("ITEAM_E2E_PASSWORD", "APP_SECRET", "JWT_SECRET"):
            value = value.replace(environment[key], "[REDACTED]")
        return value

    def run(command: list[str], cwd: Path, label: str, timeout: int = 300) -> None:
        result = subprocess.run(
            command, cwd=cwd, env=environment, capture_output=True, text=True, timeout=timeout
        )
        log = safe_text(result.stdout + result.stderr)
        (OUTPUT / f"{label}.log").write_text(log, encoding="utf-8")
        if result.returncode:
            print(log[-6000:])
            setup_error = OUTPUT / "results/setup-error.json"
            if label == "playwright" and setup_error.exists():
                print(safe_text(setup_error.read_text(encoding="utf-8")))
            raise RuntimeError(f"BROWSER_CI_{label.upper()}_FAILED")

    def start(command: list[str], cwd: Path, label: str) -> None:
        handle = (OUTPUT / f"{label}.log").open("w", encoding="utf-8")
        handles.append(handle)
        processes.append(
            subprocess.Popen(
                command,
                cwd=cwd,
                env=environment,
                stdout=handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        )

    try:
        run([sys.executable, "-m", "alembic", "upgrade", "head"], ROOT / "backend", "migrations")
        manifest = OUTPUT / "fixture.json"
        run(
            [
                sys.executable,
                str(ROOT / "scripts/acceptance/seed_browser_fixture.py"),
                "--manifest",
                str(manifest),
            ],
            ROOT / "backend",
            "fixture",
        )
        fixture = json.loads(manifest.read_text(encoding="utf-8"))
        environment["ITEAM_E2E_CAMPAIGN_ID"] = fixture["campaign_id"]
        environment["ITEAM_E2E_FRESHNESS_CAMPAIGN_ID"] = fixture["freshness_campaign_id"]
        environment["ITEAM_E2E_FRESHNESS_ANALYSIS_ID"] = fixture["freshness_source_analysis_id"]
        for key in ("CAMPAIGN_ID", "ANALYSIS_ID", "TASK_ID", "AGENT_RUN_ID"):
            environment[f"ITEAM_E2E_CLAIMS_{key}"] = fixture[f"claims_{key.lower()}"]
        environment["ITEAM_E2E_CLAIMS_RAW_SHA256"] = fixture["claims_raw_response_sha256"]
        environment["ITEAM_E2E_CLAIMS_RECEIPT_ID"] = fixture["claims_raw_receipt_id"]
        environment["ITEAM_E2E_EVALUATION_CAMPAIGN_ID"] = fixture["evaluation_campaign_id"]
        for outcome in ("MET", "NOT_MET", "INSUFFICIENT_DATA"):
            environment[f"ITEAM_E2E_EVALUATION_{outcome}_ID"] = fixture[
                "evaluation_experiment_ids"
            ][outcome]
        environment["ITEAM_E2E_EVALUATION_LEGACY_ID"] = fixture["evaluation_legacy_id"]
        run(["npm", "run", "build"], ROOT / "frontend", "frontend-build")
        start(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "18004",
            ],
            ROOT / "backend",
            "api",
        )
        start(
            ["npm", "run", "start", "--", "--hostname", "127.0.0.1", "--port", "13004"],
            ROOT / "frontend",
            "frontend",
        )
        wait_http(18004, "/health")
        wait_http(13004, "/login")
        run(["node", str(ROOT / "e2e/scripts/run.mjs")], ROOT / "e2e", "playwright", 360)
        rendered = json.loads(
            (OUTPUT / "results/browser-acceptance.json").read_text(encoding="utf-8")
        )
        if rendered["status"] != "PASS" or rendered["forbidden_requests"]:
            raise RuntimeError("BROWSER_CI_RENDERED_ACCEPTANCE_NOT_PASS")
        freshness = json.loads(
            (OUTPUT / "results/analysis-freshness.json").read_text(encoding="utf-8")
        )
        if (
            freshness["status"] != "PASS"
            or freshness["forbidden_requests"]
            or freshness["model_requests"] != 0
            or freshness["paid_consent_submitted"]
            or freshness["new_task_status"] != "BLOCKED"
            or not freshness["old_snapshot_unchanged"]
        ):
            raise RuntimeError("BROWSER_CI_FRESHNESS_ACCEPTANCE_NOT_PASS")
        claims = json.loads((OUTPUT / "results/analysis-claims.json").read_text(encoding="utf-8"))
        if (
            claims["status"] != "PASS"
            or claims["forbidden_requests"]
            or claims["model_requests"] != 0
            or claims["external_publications"] != 0
            or claims["allowed_mutations"] != 0
            or not claims["original_raw_receipts_unchanged"]
            or not claims["old_report_status_and_provenance_unchanged"]
            or not claims["free_prose_unverified"]
        ):
            raise RuntimeError("BROWSER_CI_CLAIMS_ACCEPTANCE_NOT_PASS")
        evaluation = json.loads(
            (OUTPUT / "results/experiment-evaluation.json").read_text(encoding="utf-8")
        )
        if (
            evaluation["status"] != "PASS"
            or evaluation["forbidden_requests"]
            or evaluation["model_requests"] != 0
            or evaluation["external_publications"] != 0
            or evaluation["allowed_mutations"] != 0
            or evaluation["api_response_mocks"] != 0
            or not evaluation["approved_criteria_baseline_and_results_unchanged"]
            or not evaluation["legacy_unchanged"]
        ):
            raise RuntimeError("BROWSER_CI_EXPERIMENT_EVALUATION_NOT_PASS")
        summary.update(
            status="PASS",
            browser_acceptance=rendered["status"],
            campaign_id=fixture["campaign_id"],
            fixture_analyses=len(fixture["analysis_ids"]),
            # ci-summary.json is already a safe uploaded artifact. Embed this
            # regression's bounded JSON so no workflow upload guard is widened.
            analysis_freshness=freshness,
            analysis_claims=claims,
            experiment_evaluation=evaluation,
        )
        return 0
    except Exception as error:
        summary["error_type"] = type(error).__name__
        summary["error_code"] = str(error) if str(error).isupper() else "BROWSER_CI_FAILED"
        return 1
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
        for handle in handles:
            handle.close()
        # Only selected JSON/PNG evidence is uploaded; no auth-state, env or raw logs.
        (OUTPUT / "ci-summary.json").write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps(summary))


if __name__ == "__main__":
    raise SystemExit(main())
