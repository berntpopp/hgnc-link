"""Lazily-constructed singleton HgncService for MCP tools.

The repository is opened against the already-built SQLite index (the server
lifespan bootstraps it in a background thread; see ``hgnc_link.app``). If the
index is not present yet, the service is built without a repository — tools then
return ``data_unavailable`` (or use the optional live REST fallback).
"""

from __future__ import annotations

import logging

from hgnc_link.api.client import HgncRestClient
from hgnc_link.config import settings
from hgnc_link.data.repository import HgncRepository
from hgnc_link.exceptions import DataUnavailableError
from hgnc_link.services.hgnc_service import HgncService

logger = logging.getLogger(__name__)

_service: HgncService | None = None
# Identity of the index file the built service has open (``None``: there was none), and
# whether the service was injected by a test instead.
_db_key: tuple[int, int] | None = None
_injected = False


def _stat_key() -> tuple[int, int] | None:
    try:
        stat = settings.data.db_path.stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns


def _build_service() -> HgncService:
    repo: HgncRepository | None = None
    db_path = settings.data.db_path
    if db_path.exists():
        try:
            repo = HgncRepository(db_path)
        except DataUnavailableError as exc:  # pragma: no cover - corrupt db
            logger.warning("hgnc_repo_open_failed path=%s err=%s", db_path, exc)
    rest = HgncRestClient(settings.api) if settings.api.enable_live_fallback else None
    return HgncService(repo, rest_client=rest)


def get_hgnc_service() -> HgncService:
    """Return a process-wide :class:`HgncService`, re-opened when the index file is swapped.

    A cron ``hgnc-link-data refresh`` replaces the file from another process; without the
    ``stat`` the server would serve the old (unlinked) index until it was restarted.
    """
    global _service, _db_key, _injected
    if _service is not None:
        key = None if _injected else _stat_key()
        if key is None or key == _db_key:
            return _service
        # Not closed: a worker thread may still be reading the old index.
        reset_hgnc_service(close=False)
    _db_key, _injected = _stat_key(), False
    _service = _build_service()
    return _service


def reset_hgnc_service(*, close: bool = True) -> None:
    """Drop the cached service (optionally closing its repository) so the next call re-opens it."""
    global _service
    old, _service = _service, None
    if close and isinstance(old, HgncService) and old._repo is not None:
        old._repo.close()


async def aclose_hgnc_service() -> None:
    """Close the singleton's optional REST client on shutdown and drop it.

    The live fallback is off by default (unwired dead code), but if it is opted
    in the constructed httpx client must be closed on lifespan shutdown so its
    connection pool is not leaked. Safe to call when no service was built.
    """
    global _service
    if _service is not None:
        await _service.aclose()
        _service = None


def set_hgnc_service(service: HgncService | None) -> None:
    """Override the singleton (used by tests)."""
    global _service, _injected
    _service, _injected = service, service is not None
