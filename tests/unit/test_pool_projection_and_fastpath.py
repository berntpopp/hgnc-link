"""Tests for B8 compact projection snapshot, ASCII fast-path, bounded pool, and lifecycle."""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from hgnc_link.data.repository import HgncRepository
from hgnc_link.exceptions import DataUnavailableError
from hgnc_link.mcp.service_adapters import reset_hgnc_service, set_hgnc_service
from hgnc_link.safe_fields import FORBIDDEN_CODEPOINTS, strip_forbidden
from hgnc_link.services.hgnc_service import HgncService
from hgnc_link.services.shaping import RESPONSE_MODES, shape_gene


def test_b8_compact_projection_is_byte_identical_and_skips_json_loads(
    built_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B8 snapshot: compact/minimal/standard/full projections match full-decode byte-for-byte."""
    repo = HgncRepository(built_db)
    svc = HgncService(repo)
    try:
        with repo._connection() as conn:
            rows = conn.execute("SELECT hgnc_id, symbol FROM gene ORDER BY hgnc_id").fetchall()
        assert rows

        for r in rows:
            hid, sym = r["hgnc_id"], r["symbol"]
            full_raw = repo.get_gene(hid, mode="full")
            assert full_raw is not None
            for mode in RESPONSE_MODES:
                expected_record = dict(full_raw)
                expected_record["requested_query"] = sym
                expected_record["match_type"] = "current"
                expected_bytes = json.dumps(shape_gene(expected_record, mode), sort_keys=False)
                actual_bytes = json.dumps(svc.get_gene(sym, mode=mode), sort_keys=False)
                assert actual_bytes == expected_bytes, f"mismatch for {sym} mode={mode}"

        # Prove compact skips unused JSON list columns and minimal/summary decode zero JSON.
        calls = 0
        real_loads = json.loads

        def counting_loads(s: str, *args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            return real_loads(s, *args, **kwargs)

        monkeypatch.setattr("hgnc_link.data.repository.json.loads", counting_loads)
        sample_id = rows[0]["hgnc_id"]

        calls = 0
        repo.get_gene(sample_id, mode="full")
        full_calls = calls

        calls = 0
        repo.get_gene(sample_id, mode="compact")
        compact_calls = calls

        calls = 0
        repo.get_gene(sample_id, mode="minimal")
        minimal_calls = calls

        calls = 0
        repo.get_gene(sample_id, mode="summary")
        summary_calls = calls

        assert compact_calls < full_calls
        assert minimal_calls == 0
        assert summary_calls == 0
    finally:
        repo.close()


def test_strip_forbidden_ascii_fast_path_matches_reference() -> None:
    def reference(text: str) -> str:
        return "".join(ch for ch in text if ord(ch) not in FORBIDDEN_CODEPOINTS)

    # Every ASCII code point 0x00..0x7F
    for cp in range(128):
        ch = chr(cp)
        assert strip_forbidden(ch) == reference(ch)
        sample = f"BRCA1{ch}TP53"
        assert strip_forbidden(sample) == reference(sample)

    # Every forbidden code point (including C1, zero-width, bidi)
    for cp in FORBIDDEN_CODEPOINTS:
        ch = chr(cp)
        assert strip_forbidden(f"A{ch}B") == "AB"

    # Tabs/newlines/CR are preserved, non-ASCII printable preserved, clean ASCII returned directly
    clean = "HGNC:1100 BRCA1 (17q21.31)"
    assert strip_forbidden(clean) is clean
    assert strip_forbidden("line1\tcol2\nline2\r") == "line1\tcol2\nline2\r"
    assert strip_forbidden("café\u200b\u202e") == "café"


async def test_pool_pragmas_concurrent_reads_and_close_lifecycle(built_db: Path) -> None:
    repo = HgncRepository(built_db)
    try:
        with repo._connection() as conn:
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            assert conn.execute("PRAGMA temp_store").fetchone()[0] == 2
            assert conn.execute("PRAGMA cache_size").fetchone()[0] == -2000

        def worker(_idx: int) -> dict[str, Any] | None:
            return repo.get_gene_by_symbol("BRAF")

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(worker, range(48)))
        assert len(results) == 48
        assert all(r is not None and r["symbol"] == "BRAF" for r in results)
        assert repo._pool._created <= 4

        entered = threading.Event()
        release = threading.Event()
        held: list[sqlite3.Connection] = []

        def holder() -> None:
            with repo._connection() as conn:
                held.append(conn)
                entered.set()
                release.wait(timeout=5.0)

        t = threading.Thread(target=holder)
        t.start()
        assert entered.wait(timeout=5.0)

        svc = HgncService(repo)
        await svc.aclose()
        release.set()
        t.join(timeout=5.0)
        assert not t.is_alive()

        with pytest.raises(sqlite3.ProgrammingError):
            held[0].execute("SELECT 1")
        with pytest.raises(DataUnavailableError):
            repo.get_gene("HGNC:1097")
    finally:
        repo.close()


def test_reset_hgnc_service_closes_repository(built_db: Path) -> None:
    repo = HgncRepository(built_db)
    set_hgnc_service(HgncService(repo))
    try:
        reset_hgnc_service()
        with pytest.raises(DataUnavailableError):
            repo.get_gene("HGNC:1097")
    finally:
        reset_hgnc_service()


def test_reset_hgnc_service_close_false_keeps_inflight_repo_open(built_db: Path) -> None:
    repo = HgncRepository(built_db)
    set_hgnc_service(HgncService(repo))
    try:
        reset_hgnc_service(close=False)
        assert repo.get_gene("HGNC:1097") is not None
    finally:
        repo.close()
        reset_hgnc_service()


def test_pool_open_connection_closes_conn_on_pragma_error(
    built_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hgnc_link.data import pool as pool_mod

    closed = False

    class _FailingConn:
        row_factory: object = None

        def execute(self, _sql: str) -> None:
            raise sqlite3.OperationalError("boom")

        def close(self) -> None:
            nonlocal closed
            closed = True

    monkeypatch.setattr(pool_mod.sqlite3, "connect", lambda *_a, **_kw: _FailingConn())
    with pytest.raises(DataUnavailableError):
        pool_mod.ReadOnlySqlitePool(built_db)
    assert closed is True


def test_resolve_full_mode_matches_full_gene_record(built_db: Path) -> None:
    repo = HgncRepository(built_db)
    svc = HgncService(repo)
    try:
        full_gene = repo.get_gene_by_symbol("BRAF", mode="full")
        assert full_gene is not None
        for mode in RESPONSE_MODES:
            resolved = svc.resolve("BRAF", mode=mode)
            expected = svc._resolution("BRAF", full_gene, "current", other_matches=[], mode=mode)
            assert resolved == expected
        resolved_full = svc.resolve("BRAF", mode="full")
        assert set(resolved_full) >= {
            "query",
            "hgnc_id",
            "approved_symbol",
            "name",
            "status",
            "locus_type",
            "location",
            "match_type",
            "ambiguous",
        }
    finally:
        repo.close()


def test_data_repository_has_no_services_imports() -> None:
    import ast

    repo_path = Path(__file__).resolve().parents[2] / "hgnc_link" / "data" / "repository.py"
    tree = ast.parse(repo_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("hgnc_link.services")
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("hgnc_link.services")


def test_npm_compose_declares_allowed_origins() -> None:
    text = Path("docker/docker-compose.npm.yml").read_text(encoding="utf-8")
    assert 'HGNC_LINK_ALLOWED_ORIGINS=["https://hgnc-link.genefoundry.org"]' in text
