"""Tests for logging, refresh/bootstrap, and service-adapter wiring."""

from __future__ import annotations

import logging
import shutil
import sqlite3
from pathlib import Path

import pytest

from hgnc_link.config import HgncApiConfig, HgncDataConfig
from hgnc_link.logging_config import configure_logging
from hgnc_link.services.hgnc_service import HgncService


def test_configure_logging_returns_logger() -> None:
    logger = configure_logging()
    assert logger is not None
    logger.info("test event", k="v")


async def test_bootstrap_data_non_fatal_on_missing(tmp_path: Path) -> None:
    from hgnc_link.services.refresh import bootstrap_data

    cfg = HgncDataConfig(data_dir=tmp_path, auto_bootstrap=False)
    # No network, auto_bootstrap off -> ensure_database raises, but bootstrap swallows it.
    await bootstrap_data(cfg, configure_logging())  # must not raise


async def test_bootstrap_data_success(built_db: Path) -> None:
    from hgnc_link.mcp.service_adapters import reset_hgnc_service
    from hgnc_link.services.refresh import bootstrap_data

    cfg = HgncDataConfig(data_dir=built_db.parent, db_filename=built_db.name)
    await bootstrap_data(cfg, configure_logging())
    reset_hgnc_service()


def test_refresh_scheduler_disabled_returns_none() -> None:
    from hgnc_link.services.refresh import start_refresh_scheduler

    cfg = HgncDataConfig(refresh_enabled=False)
    assert start_refresh_scheduler(cfg, logging.getLogger("test")) is None


async def test_stop_refresh_scheduler_handles_none() -> None:
    from hgnc_link.services.refresh import stop_refresh_scheduler

    await stop_refresh_scheduler(None)


def test_service_adapter_singleton_and_reset(
    monkeypatch: pytest.MonkeyPatch, built_db: Path
) -> None:
    import hgnc_link.mcp.service_adapters as adapters

    fake = HgncService(None)
    adapters.set_hgnc_service(fake)
    assert adapters.get_hgnc_service() is fake
    adapters.reset_hgnc_service()
    # Point settings at the built DB so a fresh service opens the repo.
    monkeypatch.setattr(adapters.settings.data, "data_dir", built_db.parent)
    monkeypatch.setattr(adapters.settings.data, "db_filename", built_db.name)
    monkeypatch.setattr(adapters.settings.api, "enable_live_fallback", False)
    svc = adapters.get_hgnc_service()
    assert isinstance(svc, HgncService)
    assert svc.get_diagnostics()["data_available"] is True
    adapters.set_hgnc_service(None)


def test_service_reopens_an_index_swapped_by_another_process(
    monkeypatch: pytest.MonkeyPatch, built_db: Path, tmp_path: Path
) -> None:
    """docs/deployment.md: a cron refresh swaps the file and the running server follows it."""
    import hgnc_link.mcp.service_adapters as adapters

    monkeypatch.setattr(adapters.settings.data, "data_dir", tmp_path)
    monkeypatch.setattr(adapters.settings.data, "db_filename", "hgnc.sqlite")
    adapters.set_hgnc_service(None)
    try:
        assert adapters.get_hgnc_service().get_diagnostics()["data_available"] is False

        def swap_in(release: str) -> None:
            staged = tmp_path / "staged.sqlite"
            shutil.copy(built_db, staged)
            conn = sqlite3.connect(staged)
            conn.execute("UPDATE meta SET release = ?", (release,))
            conn.commit()
            conn.close()
            staged.replace(tmp_path / "hgnc.sqlite")

        swap_in("first")
        service = adapters.get_hgnc_service()
        assert service.get_diagnostics()["release"] == "first"
        assert adapters.get_hgnc_service() is service
        swap_in("second")
        assert adapters.get_hgnc_service().get_diagnostics()["release"] == "second"
    finally:
        adapters.reset_hgnc_service()


def test_live_fallback_off_by_default_no_leaked_client(
    monkeypatch: pytest.MonkeyPatch, built_db: Path
) -> None:
    # Finding M6/D9: the unwired live REST fallback must default OFF so that
    # ``_build_service`` never constructs (and then leaks, never-closed) an httpx client.
    import hgnc_link.mcp.service_adapters as adapters

    assert HgncApiConfig().enable_live_fallback is False
    monkeypatch.setattr(adapters.settings, "api", HgncApiConfig())
    monkeypatch.setattr(adapters.settings.data, "data_dir", built_db.parent)
    monkeypatch.setattr(adapters.settings.data, "db_filename", built_db.name)
    svc = adapters._build_service()
    assert svc._rest is None
    assert svc.get_diagnostics()["live_fallback_enabled"] is False


async def test_aclose_hgnc_service_closes_rest_client() -> None:
    # Finding M6/D9: when the opt-in fallback client is built, shutdown must close it
    # so the httpx connection pool is not leaked.
    import hgnc_link.mcp.service_adapters as adapters

    closed = {"count": 0}

    class _FakeRest:
        async def aclose(self) -> None:
            closed["count"] += 1

    svc = HgncService(None, rest_client=_FakeRest())  # type: ignore[arg-type]
    adapters.set_hgnc_service(svc)
    try:
        await adapters.aclose_hgnc_service()
        assert closed["count"] == 1
    finally:
        adapters.set_hgnc_service(None)


def test_api_config_user_agent() -> None:
    cfg = HgncApiConfig(contact_email="x@y.org")
    assert "mailto:x@y.org" in cfg.user_agent
    assert HgncApiConfig(base_url="https://rest.test/").base_url == "https://rest.test"


def test_data_config_db_path(tmp_path: Path) -> None:
    cfg = HgncDataConfig(data_dir=tmp_path, db_filename="x.sqlite")
    assert cfg.db_path == tmp_path / "x.sqlite"
