"""Check the boot and readiness contracts without starting a production model."""

from pathlib import Path

import httpx
import pytest
import respx

from app.jobs.health import executor_is_ready, worker_is_ready

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.asyncio
async def test_worker_waits_for_executor_health_and_never_posts_review() -> None:
    assert await executor_is_ready("") is False
    with respx.mock(base_url="http://executor") as mock:
        route = mock.get("/health").mock(return_value=httpx.Response(503))
        assert await executor_is_ready("http://executor") is False
        route.mock(return_value=httpx.Response(200))
        assert await executor_is_ready("http://executor") is True
        assert len(mock.calls) == 2
        assert all(call.request.method == "GET" for call in mock.calls)


@pytest.mark.asyncio
async def test_missing_unix_socket_is_not_ready() -> None:
    assert await executor_is_ready("unix:///definitely/missing/inryeok-executor.sock") is False


@pytest.mark.asyncio
async def test_worker_health_requires_executor_and_database(app_client, monkeypatch) -> None:
    _, factory = app_client

    async def executor_ready(_: str) -> bool:
        return True

    monkeypatch.setattr("app.jobs.health.executor_is_ready", executor_ready)
    monkeypatch.setattr("app.jobs.health.get_session_factory", lambda: factory)
    assert await worker_is_ready() is True

    def unavailable_database():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("app.jobs.health.get_session_factory", unavailable_database)
    assert await worker_is_ready() is False


def test_boot_contract_prevents_missing_and_stale_runtime_mount() -> None:
    tmpfiles = (ROOT / "deploy/inryeok-bot-runtime.conf").read_text(encoding="utf-8")
    executor = (ROOT / "deploy/inryeok-codex-executor.service").read_text(encoding="utf-8")
    worker = (ROOT / "deploy/inryeok-bot-worker.service").read_text(encoding="utf-8")
    compose = (ROOT / "compose.yml").read_text(encoding="utf-8")
    assert "d /run/inryeok-bot 0750 inryeok-executor inryeok-worker" in tmpfiles
    assert "RuntimeDirectoryPreserve=yes" in executor
    assert "After=docker.service inryeok-codex-executor.service" in worker
    assert 'restart: "on-failure:5"' in compose
    assert '"python", "-m", "app.jobs.health"' in compose


def test_watchdog_can_diagnose_worker_failure_without_running_worker() -> None:
    unit = (ROOT / "deploy/inryeok-bot-watchdog.service").read_text(encoding="utf-8")
    script = (ROOT / "scripts/watchdog_host.sh").read_text(encoding="utf-8")
    assert "watchdog_host.sh" in unit
    assert "docker compose exec -T web python scripts/watchdog.py --apply" in script
    assert "worker_health=$health" in script
