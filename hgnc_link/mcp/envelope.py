"""MCP envelope boundary: success/_meta injection and structured errors.

Tools return a plain dict; :func:`run_mcp_tool` injects ``success`` and ``_meta``
on success, and converts any exception into a structured error dict (returned,
never raised) so the LLM sees a typed failure rather than an opaque masked
message.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, get_args

from fastmcp.tools import ToolResult
from mcp.types import TextContent
from pydantic import ValidationError as PydanticValidationError

from hgnc_link.exceptions import (
    AmbiguousQueryError,
    DataUnavailableError,
    DownloadError,
    InvalidInputError,
    NotFoundError,
    RateLimitError,
    ServiceUnavailableError,
    WithdrawnEntryError,
)
from hgnc_link.identifiers import NonSymbolQueryKind, classify_non_symbol_query
from hgnc_link.mcp._sanitize import safe_field_name, sanitize_envelope, sanitize_message
from hgnc_link.mcp.next_commands import cmd, default_error_next_commands, withdrawn_recovery
from hgnc_link.mcp.service_adapters import get_hgnc_service
from hgnc_link.safe_fields import (
    safe_allowed_values,
    safe_candidates,
    safe_replaced_by,
    safe_withdrawn_status,
)

logger = logging.getLogger(__name__)

# Per-call _meta carries dynamic fields (tool, request_id, next_commands) plus
# the fleet-standard unsafe_for_clinical_use disclaimer, which per the
# GeneFoundry Response-Envelope Standard v1 (2026-07-03 fleet decision) must be
# stamped on EVERY tool response -- success and error, at all response_modes --
# not declared once via get_server_capabilities. Static provenance (citation,
# HGNC release, research_use_notice text) still lives only in
# get_server_capabilities to conserve tokens.
_RETRYABLE = {"rate_limited", "upstream_unavailable"}
_UNSAFE_FOR_CLINICAL_USE = True


@dataclass
class McpErrorContext:
    """Per-call context so envelopes can name the failing tool and recovery."""

    tool_name: str
    fallback: dict[str, Any] | None = field(default=None)
    arguments: dict[str, Any] = field(default_factory=dict)


# The closed error_code enum (Response-Envelope Standard v1). Anything else is a
# violation, so codes entering the envelope are clamped to this set.
ErrorCode = Literal[
    "invalid_input",
    "not_found",
    "ambiguous_query",
    "upstream_unavailable",
    "rate_limited",
    "internal",
]
_ERROR_CODES: frozenset[str] = frozenset(get_args(ErrorCode))


def _clamp_error_code(code: str) -> str:
    """Clamp an arbitrary code to the closed enum; anything unknown is ``internal``."""
    return code if code in _ERROR_CODES else "internal"


class McpToolError(Exception):
    """Raised inside a tool body to emit a specific error code/message."""

    def __init__(self, *, error_code: ErrorCode, message: str) -> None:
        """Store an error code (clamped to the closed enum) and client-safe message."""
        super().__init__(message)
        self.error_code: str = _clamp_error_code(error_code)
        self.message = message


def _request_id() -> str:
    return uuid.uuid4().hex[:12]


def _elapsed_ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


def _provenance() -> dict[str, str]:
    """Response-Envelope v1.2 provenance of the loaded index, from its ``meta`` row.

    ``retrieved_at`` is the index build time: a build downloads the dumps and indexes
    them in one step. A release build pins it to the dump's ``Last-Modified`` instead.
    """
    try:
        meta = get_hgnc_service().repo.get_meta()
    except DataUnavailableError:  # only get_hgnc_diagnostics succeeds without an index
        return {}
    built = datetime.fromisoformat(meta["build_utc"]).astimezone(UTC)
    return {
        "source": "hgnc",
        "data_version": meta["release"] or meta["source_last_modified"] or "unknown",
        "retrieved_at": built.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


# FIXED, error-code-specific public messages. The message NEVER interpolates the
# caller's query/identifier or an upstream value: those carry injection prose that
# survives code-point stripping (the deepest fleet-review lesson). The actionable
# detail travels in structured, server-authored fields (field / allowed_values /
# hint / candidates / next_commands); the raw exception text stays server-side.
# Keys are the closed error_code enum (Response-Envelope Standard v1): invalid_input,
# not_found, ambiguous_query, upstream_unavailable, rate_limited, internal. The local
# HGNC index being unbuilt/unreadable maps onto upstream_unavailable (retryable — the
# boot refresh lands shortly), not a bespoke code.
_PUBLIC_MESSAGE: dict[str, str] = {
    "not_found": "The requested HGNC record was not found.",
    "ambiguous_query": "The request matched several HGNC records; see candidates.",
    "invalid_input": "The request was invalid. See field / allowed_values / hint.",
    "rate_limited": "HGNC REST rate limit hit. Retry shortly.",
    "upstream_unavailable": "HGNC data is temporarily unavailable. Retry shortly.",
    "internal": "An internal error occurred. The request was not completed.",
}

# Fixed, server-authored recovery hint for invalid_input. The exception's own
# ``hint`` is NOT surfaced (it could carry copied prose); ``field`` +
# ``allowed_values`` already carry the validated, actionable detail.
_INVALID_INPUT_HINT = "Correct the offending argument (see field and allowed_values), then retry."

# Tools whose ``query`` argument expects a gene symbol or gene id.
_SYMBOL_QUERY_TOOLS: frozenset[str] = frozenset(
    {"resolve_symbol", "get_gene", "get_gene_cross_references"}
)

# Fixed, input-free recovery hints for ``not_found`` when the missed query looks
# like a variant id, HGVS expression, or multi-word disease/free-text query (#135).
# Never echoes caller input (Response-Envelope §2a). Sibling tool names are
# pre-namespaced so the router leaves them intact; local ``search_genes`` is bare
# so the router rewrites it for the active namespace.
_NOT_FOUND_QUERY_HINTS: dict[NonSymbolQueryKind, str] = {
    "rsid": (
        "This looks like a variant id (rsID), not a gene symbol; "
        "resolve variants with a variant tool (gnomad_resolve_variant_id or vep_annotate_variant)."
    ),
    "hgvs": (
        "This looks like an HGVS variant or transcript expression, not a gene symbol; "
        "resolve variants with a variant tool (vep_annotate_variant or gnomad_resolve_variant_id) "
        "or pass the bare gene symbol."
    ),
    "free_text": (
        "This looks like free text or a disease name, not a gene symbol; "
        "for diseases use a disease tool (mondo_search_diseases or mondo_resolve_disease), "
        "or use search_genes for partial gene names."
    ),
}


def _classify(exc: BaseException) -> tuple[str, str]:
    """Return ``(error_code, fixed_public_message)`` for an exception.

    Only ``McpToolError`` supplies its own message (server-authored, raised inside
    a tool body); every other class maps to a FIXED public message so no caller
    input or upstream value is ever echoed into a caller-visible string.
    """
    if isinstance(exc, McpToolError):
        return _clamp_error_code(exc.error_code), exc.message
    if isinstance(exc, NotFoundError):  # WithdrawnEntryError subclasses this
        code = "not_found"
    elif isinstance(exc, AmbiguousQueryError):
        code = "ambiguous_query"
    elif isinstance(exc, InvalidInputError | PydanticValidationError):
        code = "invalid_input"
    elif isinstance(exc, DataUnavailableError | ServiceUnavailableError | DownloadError):
        code = "upstream_unavailable"
    elif isinstance(exc, RateLimitError):
        code = "rate_limited"
    else:
        code = "internal"
    return code, _PUBLIC_MESSAGE[code]


def _recovery_action(error_code: str) -> str:
    if error_code in _RETRYABLE:
        return "retry_backoff"
    if error_code in {"invalid_input", "not_found", "ambiguous_query"}:
        return "reformulate_input"
    return "switch_tool"


def _error_envelope(exc: BaseException, context: McpErrorContext) -> dict[str, Any]:
    error_code, message = _classify(exc)
    envelope: dict[str, Any] = {
        "success": False,
        "error_code": error_code,
        # Defensive: no forbidden code points reach the caller, whatever the path
        # (McpToolError / fixed classified strings included).
        "message": sanitize_message(message),
        "retryable": error_code in _RETRYABLE,
        "recovery_action": _recovery_action(error_code),
        "_meta": {
            "tool": context.tool_name,
            "request_id": _request_id(),
            "unsafe_for_clinical_use": _UNSAFE_FOR_CLINICAL_USE,
        },
    }
    # DEFINITIVE RULE: never copy an exception attribute verbatim into a caller-
    # visible field. Each is rebuilt from a validated identifier, a closed enum, or
    # a fixed server string; non-conforming values are dropped. sanitize_envelope()
    # is only the final code-point backstop ON TOP of this.
    if isinstance(exc, InvalidInputError):
        if exc.field is not None:
            envelope["field"] = safe_field_name(exc.field)  # identifier or <redacted>
        if exc.allowed is not None:
            envelope["allowed_values"] = safe_allowed_values(exc.allowed)  # drop prose
        if exc.hint is not None:
            envelope["hint"] = _INVALID_INPUT_HINT  # fixed server string, not exc.hint
        if exc.did_you_mean is not None:
            # A suggestion drawn from a CLOSED server vocabulary; validated through the
            # allowed-value grammar (drops anything prose-like) before it is surfaced.
            suggestion = safe_allowed_values(exc.did_you_mean)
            if suggestion:
                envelope["did_you_mean"] = suggestion
    if isinstance(exc, AmbiguousQueryError) and exc.candidates:
        safe_cands = safe_candidates(exc.candidates)  # validated ids only; name dropped
        envelope["candidates"] = safe_cands
        chain = [cmd("get_gene", query=c["hgnc_id"]) for c in safe_cands[:3]]
        envelope["_meta"]["next_commands"] = chain or [cmd("get_server_capabilities")]
    elif isinstance(exc, WithdrawnEntryError):
        replaced = safe_replaced_by(exc.replaced_by)  # validated successor ids only
        envelope["obsolete"] = True
        envelope["withdrawn_status"] = safe_withdrawn_status(exc.withdrawn_status)  # enum
        envelope["replaced_by"] = replaced
        envelope["_meta"]["next_commands"] = withdrawn_recovery(replaced)
    elif context.fallback is not None:
        envelope["_meta"]["next_commands"] = [context.fallback]
    else:
        envelope["_meta"]["next_commands"] = default_error_next_commands(
            context.tool_name, error_code, context.arguments
        )
    if (
        isinstance(exc, NotFoundError)
        and not isinstance(exc, WithdrawnEntryError)
        and context.tool_name in _SYMBOL_QUERY_TOOLS
    ):
        query_kind = classify_non_symbol_query(str(context.arguments.get("query", "")))
        if query_kind is not None:
            envelope["hint"] = _NOT_FOUND_QUERY_HINTS[query_kind]
            envelope["recovery_action"] = "switch_tool"
    # Final code-point backstop over EVERY string leaf (message, field,
    # allowed_values, hint, candidates, withdrawn_status, replaced_by, and
    # _meta.next_commands[*].arguments.*), whichever branch built them.
    return sanitize_envelope(envelope)


def build_arg_error_envelope(
    *,
    tool_name: str,
    loc: str,
    error_type: str,
    valid_params: list[str],
    signature: str,
    suggestion: str | None,
    constraints: tuple[list[str], str] | None = None,
) -> dict[str, Any]:
    """Standard invalid-input envelope for an argument-binding failure.

    When ``constraints`` is supplied the failure is an invalid *value* on a known
    argument, so ``allowed_values`` carries the valid range/enum (not the list of
    argument *names*) and the message states the constraint.
    """
    # ``loc`` is the caller-supplied argument NAME (attacker-influenceable for an
    # unexpected/unknown key). It is NEVER interpolated into the message -- it is
    # validated-or-redacted into the structured ``field`` key only. The message is
    # built solely from server-derived values: ``tool_name``, the server-computed
    # ``suggestion`` (always a real parameter name), ``signature``, and the
    # schema-derived constraint ``human`` phrase.
    safe_loc = safe_field_name(loc)
    dym = f" Did you mean `{suggestion}`?" if suggestion else ""
    if constraints is not None:
        allowed, human = constraints
        message = f"Invalid argument value for {tool_name}: {human}. See 'field'."
        allowed_values = allowed
    else:
        if error_type == "missing_argument":
            head = f"A required argument is missing for {tool_name}."
        elif error_type == "unexpected_keyword_argument":
            head = f"An unknown argument was supplied to {tool_name}."
        else:
            head = f"An argument value was invalid for {tool_name}."
        message = f"{head}{dym} See 'field'; valid names are in allowed_values."
        allowed_values = valid_params
    return sanitize_envelope(
        {
            "success": False,
            "error_code": "invalid_input",
            "message": sanitize_message(message),
            "retryable": False,
            "recovery_action": "reformulate_input",
            "field": safe_loc,
            "allowed_values": safe_allowed_values(allowed_values),
            "hint": signature,
            "_meta": {
                "tool": tool_name,
                "request_id": _request_id(),
                "elapsed_ms": 0,  # rejected before dispatch
                "next_commands": [cmd("get_server_capabilities")],
                "unsafe_for_clinical_use": _UNSAFE_FOR_CLINICAL_USE,
            },
        }
    )


async def run_mcp_tool(
    tool_name: str,
    call: Callable[[], Awaitable[dict[str, Any]]],
    *,
    context: McpErrorContext | None = None,
) -> dict[str, Any] | ToolResult:
    """Execute a tool body, returning the success dict or a structured error result.

    A success returns a plain dict (FastMCP wraps it, emitting ``structuredContent``).
    An error returns a ``ToolResult(is_error=True)`` carrying the SAME structured
    envelope plus a TextContent JSON mirror, so the protocol ``isError`` flag is set
    (Response-Envelope Standard v1: REQUIRED so a client surfaces the error to the
    model for self-correction) while the machine-readable envelope is preserved.
    """
    ctx = context or McpErrorContext(tool_name=tool_name)
    start = time.perf_counter()
    try:
        result = await call()
        if isinstance(result, dict):
            existing_meta: dict[str, Any] = result.pop("_meta", None) or {}
            success = result.pop("success", True)
            meta = {
                **existing_meta,
                "tool": tool_name,
                "request_id": _request_id(),
                "elapsed_ms": _elapsed_ms(start),
                "unsafe_for_clinical_use": _UNSAFE_FOR_CLINICAL_USE,
            }
            if success:
                meta.update(_provenance())
                if "truncated" in result:  # paged: Response-Envelope v1 section 5
                    meta["pagination"] = {
                        # search does not count its matches: total_count is null there
                        "total_count": result.get("member_count"),
                        "has_more": result["truncated"],
                        "next_cursor": None,  # paging is by offset or a higher limit
                        **(
                            {"next_offset": result["next_offset"]}
                            if "next_offset" in result
                            else {}
                        ),
                    }
                if not {"result", "results"} & result.keys():
                    result = {"result": result}  # v1 frame: one record sits under `result`
            result = {"success": success, **result, "_meta": meta}
            # Code-point backstop over the WHOLE success payload too (curated data
            # is clean, so this is a no-op there; it strips any forbidden code point
            # from a caller-echoed correlation key such as a batch row's `query`).
            result = sanitize_envelope(result)
            # A tool body may RETURN an error envelope (success:false) rather than
            # raise; it must still set the protocol isError flag, so route it through
            # the same ToolResult chokepoint as the raise path.
            if result.get("success") is False:
                return _error_tool_result(result)
        return result
    except Exception as exc:  # broad catch is the error-boundary contract
        envelope = _error_envelope(exc, ctx)
        envelope["_meta"]["elapsed_ms"] = _elapsed_ms(start)
        logger.warning(
            "mcp_tool_error tool=%s code=%s exc=%s",
            tool_name,
            envelope["error_code"],
            exc.__class__.__name__,
        )
        return _error_tool_result(envelope)


def _error_tool_result(envelope: dict[str, Any]) -> ToolResult:
    """Wrap a structured error envelope so the protocol ``isError`` flag is set."""
    return ToolResult(
        structured_content=envelope,
        content=[TextContent(type="text", text=json.dumps(envelope))],
        is_error=True,
    )
