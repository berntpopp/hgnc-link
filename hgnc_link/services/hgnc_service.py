"""Orchestration over the read-only repository (with optional live fallback).

Returns plain dicts (no envelope); the MCP layer owns ``success``/``_meta``.
The resolution cascade (HGNC ID -> current symbol -> previous symbol -> alias ->
withdrawn redirect) returns match provenance and surfaces ambiguity.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hgnc_link.constants import (
    BARE_NUMBER_NOTE,
    NCBI_SYNONYM_MATCH,
    VERSIONED_XREF_FIELDS,
    XREF_FIELDS,
    XREF_SOURCE_ALIASES,
)
from hgnc_link.exceptions import (
    AmbiguousQueryError,
    DataUnavailableError,
    InvalidInputError,
    NotFoundError,
    WithdrawnEntryError,
)
from hgnc_link.identifiers import infer_xref_source, looks_like_transcript, normalize_hgnc_id
from hgnc_link.safe_fields import (
    safe_candidates,
    safe_replaced_by,
    safe_withdrawn_status,
    strip_forbidden,
)
from hgnc_link.services.shaping import shape_gene, shape_resolution, shape_summary
from hgnc_link.services.xref_filter import (
    reject_malformed_hgnc_id,
    resolve_xref_filter,
    validate_xref_value,
    xref_tier_fields,
)

if TYPE_CHECKING:
    from hgnc_link.api.client import HgncRestClient
    from hgnc_link.data.repository import HgncRepository

_MAX_BATCH = 200
_MAX_CANDIDATES = 25
_XREF_LABELS = dict(XREF_FIELDS)

# Fixed classifications for resolve_batch item rows (never str(exc), a bypass surface).
_BATCH_AMBIGUOUS_NOTE = "Ambiguous query; several genes share this symbol -- pick one candidate."
_BATCH_INVALID_REASON = "Query was rejected as invalid input."
_BATCH_NOT_FOUND_REASON = "No HGNC record matches this query."


class HgncService:
    """High-level HGNC operations backed by the local SQLite index."""

    # Finding M6/D9: the live REST fallback is NOT wired into any operation yet --
    # resolve/get_gene/search all go through ``self.repo``, never ``self._rest``, so
    # diagnostics must not claim it is enabled just because a client object exists.
    # Before flipping this to True, guard HgncRestClient.fetch/search with a
    # ``field``-path allowlist so untrusted field names cannot reach the REST API.
    _LIVE_FALLBACK_WIRED: bool = False

    def __init__(
        self,
        repository: HgncRepository | None,
        *,
        rest_client: HgncRestClient | None = None,
    ) -> None:
        """Wire a repository (primary) and an optional REST client (fallback)."""
        self._repo = repository
        self._rest = rest_client

    def _live_fallback_enabled(self) -> bool:
        """True only when a REST client exists AND the fallback path is wired in."""
        return self._rest is not None and self._LIVE_FALLBACK_WIRED

    async def aclose(self) -> None:
        """Release the repository pool and optional REST client."""
        if self._repo is not None:
            self._repo.close()
        if self._rest is not None:
            await self._rest.aclose()

    @property
    def repo(self) -> HgncRepository:
        """Return the repository or raise a data-unavailable error."""
        if self._repo is None:
            raise DataUnavailableError(
                "The local HGNC index is not built yet. Run `hgnc-link-data build`."
            )
        return self._repo

    # -- diagnostics -----------------------------------------------------------

    def get_diagnostics(self) -> dict[str, Any]:
        """Return data-source provenance and freshness."""
        if self._repo is None:
            return {
                "data_available": False,
                "live_fallback_enabled": self._live_fallback_enabled(),
                "message": "Local HGNC index not built. Run `hgnc-link-data build`.",
            }
        meta = self._repo.get_meta()
        return {
            "data_available": True,
            "release": meta.get("release"),
            "gene_count": meta.get("gene_count"),
            "withdrawn_count": meta.get("withdrawn_count"),
            "symbol_lookup_rows": meta.get("symbol_lookup_count"),
            "schema_version": meta.get("schema_version"),
            "source_last_modified": meta.get("source_last_modified"),
            "ncbi_gene_info_last_modified": meta.get("source_ncbi_gene_info_last_modified"),
            "built_utc": meta.get("build_utc"),
            "live_fallback_enabled": self._live_fallback_enabled(),
        }

    # -- resolution ------------------------------------------------------------

    def resolve(self, query: str, mode: str = "compact") -> dict[str, Any]:
        """Resolve any symbol/ID form to a canonical record (provenance + candidates)."""
        raw = (query or "").strip()
        if not raw:
            raise InvalidInputError("query must be a non-empty symbol or HGNC ID.", field="query")
        gene, match_type, pairs = self._resolve_to_gene(raw, mode="summary")
        # Lower-tier matches point at *other* genes the caller might have meant.
        seen = {gene.get("hgnc_id")}
        others: list[dict[str, Any]] = []
        for hid, stype in pairs:
            if hid in seen:
                continue
            seen.add(hid)
            row = self.repo.get_gene(hid, mode="summary") or {"hgnc_id": hid}
            others.append(_brief(row, stype))
            if len(others) >= _MAX_CANDIDATES:
                break
        return self._resolution(raw, gene, match_type, other_matches=others, mode=mode)

    def _resolve_to_gene(
        self, raw: str, *, mode: str = "full"
    ) -> tuple[dict[str, Any], str, list[tuple[str, str]]]:
        """The one resolver path: ``(gene, match_type, symbol lookup rows)`` or a typed error."""
        if hgnc_id := normalize_hgnc_id(raw):
            return self._gene_by_id(hgnc_id, mode=mode), "hgnc_id", []
        reject_malformed_hgnc_id(raw)
        pairs = self._lookup_symbol(raw)
        if not pairs:
            return (*self._resolve_miss(raw, mode=mode), [])
        best_type = pairs[0][1]
        best = [p for p in pairs if p[1] == best_type]
        if len(best) > 1:
            raise self._ambiguity_error(raw, best_type, best)
        if (gene := self.repo.get_gene(best[0][0], mode=mode)) is None:  # pragma: no cover
            raise NotFoundError(f"No HGNC record for {best[0][0]}.")
        return gene, best_type, pairs

    def _resolve_miss(self, raw: str, *, mode: str = "full") -> tuple[dict[str, Any], str]:
        """No symbol matched: withdrawn redirect, then an external id (#133), else not_found."""
        self._raise_for_withdrawn_symbol(raw)
        source = infer_xref_source(raw)
        if source:  # Ensembl gene / RefSeq / UniProt id, or NCBIGene:<n> (value after the colon)
            field, ids = self._xref_ids(XREF_SOURCE_ALIASES[source], raw.rsplit(":", 1)[-1])
            if len(ids) > 1:
                raise self._xref_ambiguity(raw, ids)
            return self._gene_by_id(ids[0], mode=mode), field
        raise NotFoundError(f"No HGNC record matches '{raw}'.")

    def _lookup_symbol(self, raw: str) -> list[tuple[str, str]]:
        """Lookup rows, best first; HGNC's withdrawn redirect outranks an NCBI-only synonym."""
        pairs = self.repo.lookup_symbol(raw)
        if pairs and pairs[0][1] == NCBI_SYNONYM_MATCH:
            self._raise_for_withdrawn_symbol(raw)
        return pairs

    def _gene_by_id(self, hgnc_id: str, *, mode: str = "full") -> dict[str, Any]:
        gene = self.repo.get_gene(hgnc_id, mode=mode)
        if gene is not None:
            return gene
        withdrawn = self.repo.get_withdrawn(hgnc_id)
        if withdrawn is not None:
            raise WithdrawnEntryError(
                hgnc_id, status=withdrawn["status"], replaced_by=withdrawn["replaced_by"]
            )
        raise NotFoundError(f"No HGNC record for {hgnc_id}.")

    def _ambiguity_error(
        self, raw: str, best_type: str, best: list[tuple[str, str]]
    ) -> AmbiguousQueryError:
        """Build the ambiguous_query error for a symbol shared by several genes."""
        candidates = [
            _brief(self.repo.get_gene(hid, mode="summary") or {"hgnc_id": hid}, stype)
            for hid, stype in best
        ]
        return AmbiguousQueryError(
            f"'{raw}' is a {best_type} symbol for {len(best)} genes; pick one and call get_gene.",
            candidates=candidates,
        )

    def _resolution(
        self,
        raw: str,
        gene: dict[str, Any],
        match_type: str,
        *,
        other_matches: list[dict[str, Any]] | None = None,
        mode: str = "compact",
    ) -> dict[str, Any]:
        record: dict[str, Any] = {
            "query": raw,
            "hgnc_id": gene.get("hgnc_id"),
            "approved_symbol": gene.get("symbol"),
            "name": gene.get("name"),
            "status": gene.get("status"),
            "locus_type": gene.get("locus_type"),
            "location": gene.get("location"),
            "match_type": match_type,
            "ambiguous": False,
            **({"note": BARE_NUMBER_NOTE} if match_type == "hgnc_id" and raw.isdigit() else {}),
        }
        if other_matches:
            record["other_matches"] = [
                {
                    "hgnc_id": o["hgnc_id"],
                    "symbol": o.get("symbol"),
                    "symbol_type": o.get("symbol_type"),
                }
                for o in other_matches
            ]
        return shape_resolution(record, mode)

    def _raise_for_withdrawn_symbol(self, raw: str) -> None:
        withdrawn = self.repo.find_withdrawn_by_symbol(raw)
        if withdrawn:
            record = withdrawn[0]
            raise WithdrawnEntryError(
                record["withdrawn_symbol"] or raw,
                status=record["status"],
                replaced_by=record["replaced_by"],
            )

    def resolve_batch(self, queries: list[str], mode: str = "compact") -> dict[str, Any]:
        """Resolve a batch of symbols/IDs; never raises for an individual miss."""
        if not queries:
            raise InvalidInputError("queries must be a non-empty list.", field="queries")
        if len(queries) > _MAX_BATCH:
            raise InvalidInputError(
                f"Too many queries ({len(queries)}); max is {_MAX_BATCH}.",
                field="queries",
                hint=f"Split into batches of <= {_MAX_BATCH}.",
            )
        results: list[dict[str, Any]] = []
        for query in queries:
            try:
                results.append(self.resolve(query, mode))
            except WithdrawnEntryError as exc:
                # query -> code-point-stripped correlation key; status -> closed enum;
                # replaced_by -> validated ids only (never copy exception prose).
                results.append(
                    {
                        "query": strip_forbidden(query),
                        "hgnc_id": None,
                        "match_type": "withdrawn",
                        "obsolete": True,
                        "withdrawn_status": safe_withdrawn_status(exc.withdrawn_status),
                        "replaced_by": safe_replaced_by(exc.replaced_by),
                    }
                )
            except AmbiguousQueryError as exc:
                safe_cands = safe_candidates(exc.candidates)  # validated ids; name dropped
                results.append(
                    {
                        "query": strip_forbidden(query),
                        "hgnc_id": None,
                        "ambiguous": True,
                        "candidate_count": len(safe_cands),
                        "candidates": safe_cands,
                        "note": _BATCH_AMBIGUOUS_NOTE,  # fixed classification, never str(exc)
                    }
                )
            except (NotFoundError, InvalidInputError) as exc:
                results.append(
                    {
                        "query": strip_forbidden(query),
                        "hgnc_id": None,
                        "unresolved": True,
                        "reason": (  # fixed typed classification, never str(exc)
                            _BATCH_INVALID_REASON
                            if isinstance(exc, InvalidInputError)
                            else _BATCH_NOT_FOUND_REASON
                        ),
                    }
                )
        unresolved = [r["query"] for r in results if not r.get("hgnc_id")]
        return {
            "query_count": len(queries),
            "resolved_count": len(queries) - len(unresolved),
            "unresolved_count": len(unresolved),
            "unresolved_queries": unresolved,
            "results": results,
        }

    # -- records ---------------------------------------------------------------

    def get_gene(self, query: str, mode: str = "compact") -> dict[str, Any]:
        """Return the full gene record for an HGNC ID or symbol (alias/prev aware)."""
        raw = (query or "").strip()
        if not raw:
            raise InvalidInputError("query must be a non-empty symbol or HGNC ID.", field="query")
        gene, match_type, _ = self._resolve_to_gene(raw, mode=mode)
        record = dict(gene)
        record["requested_query"] = raw
        record["match_type"] = match_type
        return shape_gene(record, mode)

    def search(self, query: str, *, limit: int = 25, mode: str = "compact") -> dict[str, Any]:
        """Free-text search over symbol/name/alias/previous symbols."""
        raw = (query or "").strip()
        if not raw:
            raise InvalidInputError("query must be a non-empty search string.", field="query")
        limit = max(1, min(limit, 200))
        hits = self.repo.search(raw, limit=limit + 1)  # one extra row tells if more exist
        truncated = len(hits) > limit
        hits = hits[:limit]
        return {
            "query": raw,
            "count": len(hits),
            "truncated": truncated,
            "results": [shape_summary(h, mode) for h in hits],
        }

    def get_cross_references(
        self, query: str, *, databases: list[str] | None = None, mode: str = "compact"
    ) -> dict[str, Any]:
        """Return external cross-references for a gene (forward identifier mapping).

        ``response_mode`` selects the default field set; an explicit ``databases=``
        filter overrides the tier and returns exactly those fields.
        """
        gene, match_type, _ = self._resolve_to_gene((query or "").strip())
        wanted = resolve_xref_filter(databases)
        if wanted is None:
            wanted = xref_tier_fields(mode)
        xrefs: dict[str, Any] = {}
        for field, label in XREF_FIELDS:
            if wanted is not None and field not in wanted:
                continue
            value = gene.get(field)
            if value:
                xrefs[field] = {"database": label, "value": value}
        return {
            "hgnc_id": gene.get("hgnc_id"),
            "symbol": gene.get("symbol"),
            "match_type": match_type,
            "response_mode": mode,
            "database_count": len(xrefs),
            "cross_references": xrefs,
        }

    def lookup_by_xref(self, source: str, value: str, mode: str = "compact") -> dict[str, Any]:
        """Reverse lookup: external identifier -> HGNC gene(s).

        EXACT match first; only ``VERSIONED_XREF_FIELDS`` fall back to
        version-insensitive matching (a numeric id like ``entrez_id=673.99`` is never
        version-collapsed). A version match hitting >1 DISTINCT gene is ambiguous_query.
        """
        field = self._resolve_xref_source(source)
        val = (value or "").strip()
        if not val:
            raise InvalidInputError("value must be non-empty.", field="value")
        matched_field, hgnc_ids = self._xref_ids(field, val)
        genes = [self.repo.get_gene(hid, mode="summary") for hid in hgnc_ids]
        summaries = [shape_summary(_row(g), mode) for g in genes if g is not None]
        return {
            "source": matched_field,
            "source_label": _XREF_LABELS.get(matched_field, matched_field),
            "value": val,
            "count": len(summaries),
            "results": summaries,
        }

    def _xref_ids(self, field: str, val: str) -> tuple[str, list[str]]:
        """``(matched_field, hgnc_ids)`` for a canonical xref field; raises on a miss."""
        validate_xref_value(field, val)
        matched_field, hgnc_ids = field, self.repo.lookup_by_xref(field, val)  # exact
        if not hgnc_ids and field in VERSIONED_XREF_FIELDS:
            hgnc_ids = self.repo.lookup_by_xref_versioned(field, val)
            if len(hgnc_ids) > 1:
                raise self._xref_ambiguity(val, hgnc_ids)
        if not hgnc_ids:
            matched_field, hgnc_ids = self._mane_fallback(field, val)
        if not hgnc_ids:
            raise NotFoundError(f"No HGNC gene with {field}={val}.")
        return matched_field, hgnc_ids

    def _resolve_xref_source(self, source: str) -> str:
        field = XREF_SOURCE_ALIASES.get((source or "").strip().lower())
        if field is None:
            raise InvalidInputError(
                f"Unknown cross-reference source '{source}'.",
                field="source",
                allowed=sorted(set(XREF_SOURCE_ALIASES.values())),
                hint="e.g. entrez_id, ensembl_gene_id, uniprot, omim, refseq, mane_select.",
            )
        return field

    def _mane_fallback(self, field: str, val: str) -> tuple[str, list[str]]:
        """Resolve a MANE transcript back to its gene, ONLY for a refseq/ensembl source.

        Never fires for another named source (e.g. ``omim_id``): the caller's source is
        not silently overridden. Returns ``(matched_field, ids)``.
        """
        if field not in ("refseq_accession", "ensembl_gene_id") or not looks_like_transcript(val):
            return field, []
        ids = self.repo.lookup_by_xref_versioned("mane_select", val)
        if len(ids) > 1:
            raise self._xref_ambiguity(val, ids)
        return ("mane_select" if ids else field), ids

    def _xref_ambiguity(self, val: str, hgnc_ids: list[str]) -> AmbiguousQueryError:
        candidates = [
            _brief(self.repo.get_gene(hid, mode="summary") or {"hgnc_id": hid}, "current")
            for hid in hgnc_ids
        ]
        return AmbiguousQueryError(
            f"'{val}' matched {len(hgnc_ids)} genes after version normalization; pick one.",
            candidates=candidates,
        )

    def get_gene_group(
        self, group: str, *, limit: int = 200, offset: int = 0, mode: str = "compact"
    ) -> dict[str, Any]:
        """Return the member genes of a gene group/family (by id or name).

        Members are globally symbol-ordered, so ``offset``/``limit`` paginate
        deterministically; ``truncated``/``next_offset`` signal more pages.
        """
        raw = (group or "").strip()
        if not raw:
            raise InvalidInputError("group must be a group id or name.", field="group")
        limit = max(1, min(limit, 1000))
        offset = max(0, offset)
        if raw.isdigit():
            group_id: str | None = raw
            group_name = self.repo.group_name_for_id(raw)
            if group_name is None:
                raise NotFoundError(f"No HGNC gene group with id {raw}.")
        else:
            matches = self.repo.resolve_group_name(raw)
            if not matches:
                raise NotFoundError(f"No HGNC gene group matching '{raw}'.")
            exact = [m for m in matches if (m["group_name"] or "").lower() == raw.lower()]
            chosen = exact[0] if exact else matches[0]
            group_id = chosen["group_id"]
            group_name = chosen["group_name"]
            if len(matches) > 1 and not exact:
                return {
                    "query": raw,
                    "ambiguous": True,
                    "match_count": len(matches),
                    "matches": matches[:50],
                    "note": "Multiple groups matched; call get_gene_group with a group id.",
                }
        hgnc_ids = self.repo.group_members(group_id=group_id, group_name=group_name)
        member_count = len(hgnc_ids)
        page_ids = hgnc_ids[offset : offset + limit]
        genes = [self.repo.get_gene(hid, mode="summary") for hid in page_ids]
        members = [shape_summary(_row(g), mode) for g in genes if g is not None]
        truncated = (offset + len(page_ids)) < member_count
        return {
            "group_id": group_id,
            "group_name": group_name,
            "member_count": member_count,
            "returned": len(members),
            "offset": offset,
            "limit": limit,
            "truncated": truncated,
            "next_offset": (offset + limit) if truncated else None,
            "members": members,
        }


def _row(gene: dict[str, Any]) -> dict[str, Any]:
    """A result row of a gene list: the summary plus what only standard/full return."""
    return {**_brief(gene, "current"), "locus_group": gene.get("locus_group")}


def _brief(gene: dict[str, Any], symbol_type: str) -> dict[str, Any]:
    """Compact candidate/summary view of a gene."""
    return {
        "hgnc_id": gene.get("hgnc_id"),
        "symbol": gene.get("symbol"),
        "name": gene.get("name"),
        "locus_type": gene.get("locus_type"),
        "status": gene.get("status"),
        "symbol_type": symbol_type,
    }
