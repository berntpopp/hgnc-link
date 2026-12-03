"""Response-mode projection for HGNC payloads.

``standard`` / ``full`` are the identity (the complete record). ``compact``
(the default) drops dates, raw provenance, and rarely-needed name variants.
``minimal`` keeps only the identity + locus + the two anchor cross-references.
"""

from __future__ import annotations

from typing import Any

from hgnc_link.data.repository import _GENE_DROP_COMPACT, _GENE_FULL_ONLY, _GENE_KEEP_MINIMAL

RESPONSE_MODES: tuple[str, ...] = ("minimal", "compact", "standard", "full")
DEFAULT_RESPONSE_MODE = "compact"

_PRESERVE_KEYS: frozenset[str] = frozenset({"_meta", "success"})

# Fields kept in minimal mode for a resolve_symbol success payload.
_RESOLUTION_MINIMAL: frozenset[str] = frozenset(
    {"query", "hgnc_id", "approved_symbol", "match_type", "note"}
)


def shape_resolution(record: dict[str, Any], mode: str) -> dict[str, Any]:
    """Project a resolve_symbol success payload to the requested verbosity.

    ``standard``/``full`` are the identity; ``minimal`` keeps only the identity
    anchors; ``compact`` (default) drops null/empty values. The payload never
    carries a ``candidates`` array on success (ambiguity is a separate error).
    """
    if mode == "minimal":
        return {k: v for k, v in record.items() if k in _RESOLUTION_MINIMAL}
    if mode in ("standard", "full"):
        return record
    return {k: v for k, v in record.items() if v is not None and v != [] and v != ""}


def shape_gene(record: dict[str, Any], mode: str) -> dict[str, Any]:
    """Project a flat gene-record payload to the requested verbosity.

    ``full`` is the complete record; ``standard`` is the complete record minus the
    internal-only provenance fields (``_GENE_FULL_ONLY``), so escalating
    ``standard``->``full`` genuinely returns more (issue #26 D3).
    """
    if mode == "full":
        return record
    if mode == "standard":
        return {k: v for k, v in record.items() if k not in _GENE_FULL_ONLY}
    if mode == "minimal":
        return {k: v for k, v in record.items() if k in _GENE_KEEP_MINIMAL}
    # compact: drop verbose fields, and drop empty list/None values for brevity.
    out: dict[str, Any] = {}
    for key, value in record.items():
        if key in _GENE_DROP_COMPACT and key not in _PRESERVE_KEYS:
            continue
        if key not in _PRESERVE_KEYS and (value is None or value == [] or value == ""):
            continue
        out[key] = value
    return out


# Summary-row detail only `standard`/`full` return (`locus_type` already says more), so
# the modes differ on a row without empty values too (Behaviour Conformance v1).
_SUMMARY_FULL_ONLY: frozenset[str] = frozenset({"locus_group"})


def shape_summary(summary: dict[str, Any], mode: str) -> dict[str, Any]:
    """Project a search/resolve summary row to the requested verbosity."""
    if mode == "minimal":
        keep = {"hgnc_id", "symbol", "match_type", "symbol_type"}
        return {k: v for k, v in summary.items() if k in keep}
    if mode in ("standard", "full"):
        return summary
    # compact: drop null/empty and the standard/full-only detail.
    return {
        k: v
        for k, v in summary.items()
        if k not in _SUMMARY_FULL_ONLY and v is not None and v != ""
    }
