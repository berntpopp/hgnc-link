"""Read-only SQLite repository for the built HGNC index.

All indexes are pre-computed by the builder, so this layer only reads rows and
decodes the JSON list columns back into Python lists. FTS5 queries are sanitized
so raw user text never reaches ``MATCH`` (which can raise on operator
characters), with a ``LIKE`` fallback for pathological input.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hgnc_link.constants import JSON_LIST_COLUMNS, NCBI_SYNONYM_MATCH
from hgnc_link.data.pool import ReadOnlySqlitePool
from hgnc_link.exceptions import DataUnavailableError
from hgnc_link.identifiers import normalize_hgnc_id, strip_accession_version

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
# Priority used when a symbol resolves to several lookup rows.
_TYPE_PRIORITY = {"current": 0, "previous": 1, "alias": 2, NCBI_SYNONYM_MATCH: 3}
_SUMMARY_COLUMNS: frozenset[str] = frozenset(
    {"hgnc_id", "symbol", "name", "status", "locus_group", "locus_type", "location"}
)
# Projection column sets shared with ``hgnc_link.services.shaping`` so the data layer
# never imports from the service layer.
_GENE_DROP_COMPACT: frozenset[str] = frozenset(
    {
        "date_approved_reserved",
        "date_symbol_changed",
        "date_name_changed",
        "date_modified",
        "uuid",
        "location_sortable",
        "lsdb",
        "ena",
        "pubmed_id",
        "rna_central_id",
        "agr",
        "cosmic",
        "orphanet",
        "alias_name",
        "prev_name",
    }
)
_GENE_FULL_ONLY: frozenset[str] = frozenset({"uuid", "location_sortable"})
_GENE_KEEP_MINIMAL: frozenset[str] = frozenset(
    {
        "query",
        "requested_query",
        "hgnc_id",
        "symbol",
        "name",
        "status",
        "locus_group",
        "locus_type",
        "location",
        "match_type",
        "entrez_id",
        "ensembl_gene_id",
        "_meta",
    }
)


def _escape_like(text: str) -> str:
    """Escape LIKE wildcards (``%``/``_``) and the escape char in a literal value.

    RefSeq/CCDS accessions embed ``_`` (``NM_024426``), which LIKE would otherwise
    treat as a single-character wildcard; escape them so only the ``.%`` version
    suffix we append is a wildcard.
    """
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class HgncRepository:
    """Read-only access to the built HGNC SQLite index."""

    def __init__(self, db_path: Path | str) -> None:
        """Open a read-only connection to the HGNC database."""
        self._path = Path(db_path)
        # Caller-visible messages are FIXED: the on-disk path and the raw sqlite
        # ``str(exc)`` are internal detail (a local filesystem path) that must not
        # reach the model through the ``data_unavailable`` envelope. The original
        # cause is preserved via ``from exc`` for server-side tracebacks only.
        if not self._path.exists():
            raise DataUnavailableError(
                "The local HGNC index is not available. Build it with `hgnc-link-data build`."
            )
        self._pool = ReadOnlySqlitePool(self._path)

    def _connection(self) -> AbstractContextManager[sqlite3.Connection]:
        return self._pool.connection()

    @property
    def _conn(self) -> sqlite3.Connection:
        """Legacy read-only connection handle for callers/tests inspecting SQLite directly."""
        return self._pool.compat_connection()

    # -- provenance ------------------------------------------------------------

    def get_meta(self) -> dict[str, Any]:
        """Return build provenance from the ``meta`` table."""
        try:
            row = self._pool.fetchone("SELECT * FROM meta WHERE id = 1")
        except sqlite3.Error as exc:
            raise DataUnavailableError(
                "The local HGNC index is unreadable. Rebuild it with `hgnc-link-data build`."
            ) from exc
        if row is None:
            raise DataUnavailableError(
                "The local HGNC index has no build metadata. Rebuild it with `hgnc-link-data build`."
            )
        return dict(row)

    # -- gene records ----------------------------------------------------------

    def _gene_from_row(self, row: sqlite3.Row, *, mode: str = "full") -> dict[str, Any]:
        skip: frozenset[str] | None = None
        keep: frozenset[str] | None = None
        if mode == "compact":
            skip = _GENE_DROP_COMPACT
        elif mode == "standard":
            skip = _GENE_FULL_ONLY
        elif mode == "minimal":
            keep = _GENE_KEEP_MINIMAL
        elif mode == "summary":
            keep = _SUMMARY_COLUMNS
        record: dict[str, Any] = {}
        for key in row.keys():  # noqa: SIM118 - sqlite3.Row iterates values, not keys
            if key == "symbol_upper":
                continue
            if skip is not None and key in skip:
                continue
            if keep is not None and key not in keep:
                continue
            value = row[key]
            if key in JSON_LIST_COLUMNS:
                record[key] = json.loads(value) if value else []
            else:
                record[key] = value
        return record

    def get_gene(self, hgnc_id: str, *, mode: str = "full") -> dict[str, Any] | None:
        """Return the gene record for an HGNC ID (projected by ``mode``), or ``None``."""
        row = self._pool.fetchone("SELECT * FROM gene WHERE hgnc_id = ?", (hgnc_id,))
        return self._gene_from_row(row, mode=mode) if row is not None else None

    def get_gene_by_symbol(self, symbol: str, *, mode: str = "full") -> dict[str, Any] | None:
        """Return the gene whose approved symbol matches (case-insensitive)."""
        row = self._pool.fetchone("SELECT * FROM gene WHERE symbol_upper = ?", (symbol.upper(),))
        return self._gene_from_row(row, mode=mode) if row is not None else None

    # -- resolution ------------------------------------------------------------

    def lookup_symbol(self, symbol: str) -> list[tuple[str, str]]:
        """Return ``(hgnc_id, symbol_type)`` rows for a symbol, best type first."""
        rows = self._pool.fetchall(
            "SELECT hgnc_id, symbol_type FROM symbol_lookup WHERE lookup_symbol = ?",
            (symbol.upper(),),
        )
        pairs = [(r["hgnc_id"], r["symbol_type"]) for r in rows]
        pairs.sort(key=lambda p: _TYPE_PRIORITY.get(p[1], 9))
        return pairs

    def get_withdrawn(self, hgnc_id: str) -> dict[str, Any] | None:
        """Return a withdrawn record by HGNC ID, or ``None``."""
        row = self._pool.fetchone("SELECT * FROM withdrawn WHERE hgnc_id = ?", (hgnc_id,))
        return self._withdrawn_from_row(row) if row is not None else None

    def find_withdrawn_by_symbol(self, symbol: str) -> list[dict[str, Any]]:
        """Return withdrawn records whose withdrawn symbol matches (case-insensitive)."""
        rows = self._pool.fetchall(
            "SELECT * FROM withdrawn WHERE withdrawn_symbol_upper = ?",
            (symbol.upper(),),
        )
        return [self._withdrawn_from_row(r) for r in rows]

    @staticmethod
    def _withdrawn_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "hgnc_id": row["hgnc_id"],
            "status": row["status"],
            "withdrawn_symbol": row["withdrawn_symbol"],
            "replaced_by": json.loads(row["replaced_by"]) if row["replaced_by"] else [],
        }

    # -- search ----------------------------------------------------------------

    def search(self, query: str, *, limit: int) -> list[dict[str, Any]]:
        """FTS search over symbol/name/alias/prev; returns ranked summary rows."""
        match = self._fts_query(query)
        sql = (
            "SELECT g.hgnc_id, g.symbol, g.name, g.locus_group, g.locus_type, "
            "g.status, g.location, bm25(gene_fts) AS rank "
            "FROM gene_fts JOIN gene g ON g.hgnc_id = gene_fts.hgnc_id "
            "WHERE gene_fts MATCH ? ORDER BY rank LIMIT ?"
        )
        try:
            rows = self._pool.fetchall(sql, (match, limit))
        except sqlite3.Error:
            rows = self._search_like(query, limit=limit)
        return [self._summary_from_row(r) for r in rows]

    def _search_like(self, query: str, *, limit: int) -> list[sqlite3.Row]:
        pattern = "%" + query.replace("%", "").replace("_", "") + "%"
        sql = (
            "SELECT hgnc_id, symbol, name, locus_group, locus_type, status, location, "
            "0.0 AS rank FROM gene "
            "WHERE symbol_upper LIKE ? OR UPPER(name) LIKE ? ORDER BY symbol LIMIT ?"
        )
        up = pattern.upper()
        return self._pool.fetchall(sql, (up, up, limit))

    @staticmethod
    def _summary_from_row(row: sqlite3.Row) -> dict[str, Any]:
        rank = row["rank"]
        return {
            "hgnc_id": row["hgnc_id"],
            "symbol": row["symbol"],
            "name": row["name"],
            "locus_group": row["locus_group"],
            "locus_type": row["locus_type"],
            "status": row["status"],
            "location": row["location"],
            "score": round(-rank, 4) if rank else 0.0,
        }

    @staticmethod
    def _fts_query(text: str) -> str:
        """Build a safe FTS5 MATCH string (token OR, last token prefix-matched)."""
        tokens = _FTS_TOKEN_RE.findall(text or "")
        if not tokens:
            return '""'
        quoted = [f'"{tok}"' for tok in tokens[:-1]]
        quoted.append(f'"{tokens[-1]}"*')
        return " OR ".join(quoted)

    # -- cross references ------------------------------------------------------

    def lookup_by_xref(self, source: str, value: str) -> list[str]:
        """Return HGNC IDs whose ``source`` cross-reference EXACTLY equals ``value``."""
        rows = self._pool.fetchall(
            "SELECT DISTINCT hgnc_id FROM xref WHERE source = ? AND value_upper = ?",
            (source, value.strip().upper()),
        )
        return [r["hgnc_id"] for r in rows]

    def lookup_by_xref_versioned(self, source: str, value: str) -> list[str]:
        """Version-insensitive reverse lookup, for id types that carry a ``.<version>``.

        The id a caller holds and the id HGNC indexes may differ only by a trailing
        sequence version (VEP/GENCODE emit ``ENSG…​.23`` while HGNC stores the
        unversioned form; ``mane_select`` is stored *with* its version). So the query
        and the stored value are compared with their version suffix normalised away.

        The version component MUST be ``.<digits>`` and nothing else: an exact-then-
        digits fullmatch in Python (not a bare ``LIKE base.%``) so ``NM_1`` never
        matches ``NM_1.BAD`` and a base collision cannot smuggle in a longer accession.
        Distinct genes sharing a base are all returned (the caller raises
        ambiguous_query rather than silently merging them).
        """
        base = strip_accession_version(value.strip().upper())
        like = _escape_like(base) + ".%"
        rows = self._pool.fetchall(
            "SELECT DISTINCT value_upper, hgnc_id FROM xref "
            "WHERE source = ? AND (value_upper = ? OR value_upper LIKE ? ESCAPE '\\')",
            (source, base, like),
        )
        exact = re.compile(re.escape(base) + r"(\.\d+)?$")
        seen: list[str] = []
        for row in rows:
            if exact.fullmatch(row["value_upper"]) and row["hgnc_id"] not in seen:
                seen.append(row["hgnc_id"])
        return seen

    # -- gene groups -----------------------------------------------------------

    def group_members(self, *, group_id: str | None, group_name: str | None) -> list[str]:
        """Return HGNC IDs belonging to a gene group, ordered by symbol.

        The stable, global symbol ordering (resolved in SQL via a join to ``gene``)
        is what makes ``offset``/``limit`` pagination partition the membership
        without overlaps or skips.
        """
        if group_id is not None:
            rows = self._pool.fetchall(
                "SELECT DISTINCT gg.hgnc_id, g.symbol FROM gene_group gg "
                "JOIN gene g ON g.hgnc_id = gg.hgnc_id "
                "WHERE gg.group_id = ? ORDER BY g.symbol, gg.hgnc_id",
                (str(group_id),),
            )
        else:
            rows = self._pool.fetchall(
                "SELECT DISTINCT gg.hgnc_id, g.symbol FROM gene_group gg "
                "JOIN gene g ON g.hgnc_id = gg.hgnc_id "
                "WHERE UPPER(gg.group_name) = ? ORDER BY g.symbol, gg.hgnc_id",
                ((group_name or "").upper(),),
            )
        return [r["hgnc_id"] for r in rows]

    def resolve_group_name(self, name: str) -> list[dict[str, str]]:
        """Return ``{group_id, group_name}`` entries matching a name (LIKE)."""
        rows = self._pool.fetchall(
            "SELECT DISTINCT group_id, group_name FROM gene_group "
            "WHERE UPPER(group_name) LIKE ? ORDER BY group_name",
            (f"%{name.upper()}%",),
        )
        return [{"group_id": r["group_id"], "group_name": r["group_name"]} for r in rows]

    def group_name_for_id(self, group_id: str) -> str | None:
        """Return the display name for a group id, or ``None``."""
        row = self._pool.fetchone(
            "SELECT group_name FROM gene_group WHERE group_id = ? LIMIT 1",
            (str(group_id),),
        )
        return row["group_name"] if row is not None else None

    def close(self) -> None:
        """Release all pooled database connections."""
        self._pool.close()


def normalize_id_query(value: str) -> str | None:
    """Convenience re-export: canonical ``HGNC:NNNN`` form, or ``None``."""
    return normalize_hgnc_id(value)
