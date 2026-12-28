# Changelog

All notable changes to hgnc-link are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [3.1.3] - 2026-12-28

### Fixed

- Return targeted switch-tool hints when a `not_found` symbol query looks like an rsID, HGVS/transcript expression, or disease name (#152, fixes #135).
- The server re-opens the index when a refresh swaps the file, as documented; it used to serve the old data until it was restarted.
- A failed or interrupted build no longer leaves the download validators behind, which made later refreshes report the old index as up to date; a missing local dump is downloaded again.

### Changed

- Re-pin the immutable HGNC data release to `data-hgnc-c7390dd5c84d1512` (HGNC complete set Last-Modified 2026-12-18 + NCBI Gene synonyms Last-Modified 2026-12-28; 45,633 genes, 5,292 withdrawn, 131,279 symbol lookup rows).
- Align `docker/docker-compose.npm.yml` with Deploy Contract Standard v1 (`name: hgnc-link`, `GF_IMAGE` fallback, explicit data volume name, and fleet internal subnet `10.251.4.0/28`).
- Adopt `genefoundry-core` v0.2.1, refresh the dependency lock, and bump codeql-action to v4.39.6.

## [3.1.2] - 2026-12-03

### Changed

- Adopt `genefoundry-core` v0.2.0 (`ReadOnlySqlitePool` with 64 MiB `mmap_size`, build-time `finalize_readonly_db()` running `ANALYZE` + `PRAGMA optimize`, and `DataVersionHeaderMiddleware` emitting `X-GF-Data-Version`).

## [3.1.1] - 2026-12-03

### Changed

- Re-pin the data release to `data-hgnc-30e0365d83c24990` (HGNC complete set Last-Modified 2026-12-01 + NCBI Gene synonyms Last-Modified 2026-12-01; 45,585 genes, 5,292 withdrawn, 131,193 symbol lookup rows).
- SQLite read path optimization and hardening: bounded read-only connection pool (`hgnc_link/data/pool.py`), compact column projection, ASCII fast-path normalization, `asyncio.to_thread` offload, unused `orjson` removal, and CI/Docker hardening.
- Allowlist `hgnc_link/data/pool.py` in `container-release.json`'s `data.image_allowlist`.

## [3.1.0] - 2026-11-26

### Added

- `search_genes` and `get_gene_group` report `_meta.pagination` with `total_count`, `has_more`
  and `next_cursor` (always `null`), as Response-Envelope Standard v1 §5 asks. `search_genes`
  does not count its matches, so its `total_count` is `null`; it now returns `truncated`,
  which is true when more hits exist than `limit`. `get_gene_group` also carries `next_offset`.

## [3.0.0] - 2026-11-26

Adopts the Response-Envelope Standard v1.2 (#138).

### Changed (BREAKING)

- Every successful result is the standard frame `{success, result | results, _meta}`. A
  tool that returned one record at the top level (`resolve_symbol`, `get_gene`,
  `get_gene_cross_references`, `get_gene_group`, `get_server_capabilities`,
  `get_hgnc_diagnostics`) now returns it unchanged under `result`: read
  `result.approved_symbol` instead of `approved_symbol`. The list tools (`results`) and
  error envelopes keep their shape. The output schemas follow.

- The result rows of `search_genes` return `locus_group` only at `response_mode` `standard`
  and `full` (`locus_type` stays in every mode); the rows of `resolve_gene_by_xref` and
  `get_gene_group` gain it there. Before, `compact` and `full` returned identical rows
  unless a field was empty.

### Added

- Provenance on every successful result: `_meta.source` (`hgnc`), `_meta.data_version`
  (the HGNC release the local index was built from) and `_meta.retrieved_at` (RFC 3339
  UTC build time of that index, when its dumps were fetched).
- `_meta.elapsed_ms` on every result, success and error.
- Tests run every data tool against the fixture index and validate each result against
  the envelope JSON Schema (berntpopp/genefoundry-envelope v1.2.0, vendored with its
  sha256).

## [2.5.0] - 2026-11-20

### Added

- `resolve_symbol`, `get_gene` and `get_gene_cross_references` resolve an Ensembl gene id,
  RefSeq accession, UniProt accession or `NCBIGene:<n>` CURIE through the cross-reference
  index instead of returning `not_found`; `match_type` names the id type that matched
  (`ensembl_gene_id`, `entrez_id`, `refseq_accession`, `mane_select`, `uniprot_ids`). A
  symbol match still wins, and a bare number is still an HGNC id (#133). All id forms are
  case-insensitive.
- `resolve_symbols_batch` therefore translates a list of external ids in one call (one
  row per input, each keeping its `query`), and now returns `unresolved_queries`, the
  inputs with no single match (#133).
- The `resolve_symbol` description tells callers, right after its first sentence, to call
  `resolve_symbols_batch` once for 2 or more genes instead of once per gene.
- A bare number is still read as an HGNC id, and the result now says so: it carries a
  `note` (in every `response_mode`, also on batch rows), and `next_commands` adds
  `resolve_gene_by_xref(source="entrez_id", value=<the number>)` for the NCBI Gene reading.

### Changed

- An unresolved `resolve_symbols_batch` row no longer carries a `hint` pointing to
  `resolve_gene_by_xref`, and a `resolve_symbol` / `get_gene` miss no longer suggests it
  in `next_commands`: that lookup has already been tried.

## [2.4.3] - 2026-11-19

- Re-pin the data release to `data-hgnc-d1c34e1547c96761` (HGNC 2026-11-13 + NCBI Gene synonyms, so `ncbi_synonym` matches are served by the container).

## [2.4.2] - 2026-11-19

- Tool descriptions lead with what each tool returns (D1, Tool-Schema Documentation v1.1).

## [2.4.1] - 2026-11-19

### Fixed

- `resolve_symbol` description now lists every field it returns (`name`, `status`,
  `locus_type`, `location`), and says `location` is the cytogenetic band (chromosome
  location); `get_gene` says the same. A contract test checks every field the
  description names is actually returned (#128).

## [2.4.0] - 2026-11-18

### Added

- **NCBI Gene synonyms** (#125). The index build joins the `Synonyms` column of NCBI's
  `Homo_sapiens.gene_info.gz` on the Entrez Gene ID HGNC assigns. `get_gene` returns them
  as the separate `ncbi_gene_synonyms` field (compact, standard, full); HGNC's
  `alias_symbol` / `prev_symbol` are unchanged and nothing is merged into them.
  `resolve_symbol` and `resolve_symbols_batch` resolve a symbol only NCBI lists with the new
  `match_type` `ncbi_synonym`, ranked below every HGNC match and the withdrawn redirect;
  one shared by several genes is `ambiguous_query`. Example: NUTM2G has HGNC previous
  symbol `FAM22G` and NCBI synonyms `FAM22G`, `NUTMG`, so `NUTMG` now resolves.
- Provenance for the new source: `meta` columns, `ncbi_gene_info_last_modified` in
  `get_hgnc_diagnostics`, an `ncbi_gene_synonyms` block in `get_server_capabilities`, the
  dump URL / SHA-256 / `Last-Modified` and `supplementary_sources` in the data-release
  manifest, and `HGNC_LINK_DATA__NCBI_GENE_INFO_URL`.

### Changed

- The schema change is additive and `SCHEMA_VERSION` stays 1: this version still serves
  the pinned data release, which has no NCBI synonyms. They appear in the container only
  after a new data release is published and re-pinned.
- Requires data release for NCBI synonyms to appear.

### Security

- The `safe_fields` identifier grammars anchor with `\Z` instead of `$`, so a value with a
  trailing newline no longer passes; a new test feeds hostile NCBI synonyms (prose,
  injection phrases, bidi/zero-width/control code points, over-long, HTML/markdown, URLs)
  and asserts each is dropped at ingest.

## [2.3.0] - 2026-11-18

### Changed

- Upgrade FastMCP 3.4 → 4.2.2 and MCP SDK 1.x → 2.x; supports the 2026-07-28 sessionless
  protocol era alongside the legacy handshake.
- Not-found reflection guard Layer 3 (protocol backstop) ported to the SDK 2 request-handler
  API (`get_request_handler`/`add_request_handler`); resource/prompt dispatch failures still
  return fixed, input-free messages, now as `MCPError` with code -32602.
- Tool annotations use the SDK 2 snake_case fields; `httpx2`/`httpcore2` loggers are pinned
  to WARNING like their httpx counterparts.
- Security: SDK 2 echoes an unknown JSON-RPC method name in the METHOD_NOT_FOUND error `data`;
  a low-level middleware now strips it (fixed `Method not found`, -32601, no `data`) in both
  eras, and the log-scrub filter covers the SDK 2 `mcp.server.runner` dropped-frame records.
- New test drives `server/discover` → `tools/list` → `tools/call` over the modern era.

## [2.2.2] - 2026-11-13

### Changed

- Release built with genefoundry-router v0.10.17 reusable workflows (recovery/attestation fixes).
- CI: re-pin the reusable container CI/release workflows to genefoundry-router v0.10.17 (`2cd86e3`), picking up the release recovery-path (v0.10.14), validate-config evidence-predicate (v0.10.16), and recovery attestation / GHCR tag-race / partial-rerun fixes (v0.10.17).

## [2.2.1] - 2026-11-13

### Fixed

- `/health` no longer re-hashes the whole served SQLite on every probe. The runtime-v1
  data identity is verified once and cached, keyed on the file's path, inode, size,
  mtime and the pinned digest; any stat change re-verifies (same approach as mgi-link).
  Repeated `/health` drops from ~35-40 ms to ~2 ms locally.

## [2.2.0] - 2026-11-13

### Changed

- **Container data mode `upstream-live` -> `external-reference`** (genefoundry-router#63
  option A). The container no longer downloads the HGNC dumps at boot: a one-shot
  `hgnc-data-init` service runs the new `hgnc-link-data materialize-data`, which restores the
  pinned data release `data-hgnc-74d1fd0b58288e57` (HGNC complete set Last-Modified
  2026-11-10, 45,387 genes) from this repository's GitHub releases, verifies the
  `hgnc.sqlite.gz` and expanded SQLite SHA-256 and the schema, and atomically selects
  `/data/current`. The server mounts the volume read-only
  (`HGNC_LINK_DATA__DB_FILENAME=current/hgnc.sqlite`); the image now uses `CMD python server.py`.
- `/health` adds `release_identity.data_identity` (`expected` from the pin, `actual` re-proved
  from the served bytes); `container-release.json` adopts `data_identity_contract: runtime-v1`
  with the `immutable-bundle` smoke profile, so every release proves the data it serves.
- The SQLite snapshot uses a rollback journal instead of WAL so it can be served from a
  read-only mount.

### Added

- Data-release pipeline (genefoundry-router#63 option A): `hgnc-link-data build --reproducible`
  pins `build_utc` to the complete set's `Last-Modified` and omits the build duration, so the
  same dumps always build to the same SQLite bytes; `hgnc-link-data package` writes the
  content-addressed `data-hgnc-<sha16>` assets (gzip bundle, manifest, owner authorization,
  `SHA256SUMS`). `.github/workflows/data-release.yml` downloads each dump once per weekly run
  and publishes through the owner-reviewed `data-release` environment.
- `release/data-authorization.json`: the repository owner's 2026-11-13 redistribution decision
  for the CC0 HGNC dumps, with the HGNC licence quote and the recommended attribution.

### Removed

- `docker/entrypoint.sh` (boot-time `hgnc-link-data refresh`) and the Compose `refresh`
  tools-profile service. `make data` / `make data-refresh` and host cron remain for a source
  checkout.

## [2.1.14] - 2026-11-13

### Changed

- CI: re-pin the reusable container CI/release workflows to genefoundry-router v0.10.14 (`bda1aca`), which fixes the release re-run/recovery path (genefoundry-router #277).

## [2.1.13] - 2026-11-11

### Fixed

- Fleet dependency + security sweep: joserfc 1.8.0 (GHSA high), fastmcp / fastmcp-slim 3.4.11 (>=3.4.10),
  opentelemetry-api 1.45.2 (>=1.45.1); setup-python 7.1.0, setup-uv 10.3.3, codeql-action 4.39.1.

## [2.1.12] - 2026-10-28

### Fixed

- Re-release of 2.1.11: pin the router reusable workflows to genefoundry-router v0.10.10, whose
  refreshed control ledger lets the container release pass "Enforce fleet release controls" (2.1.11 was
  tagged but never published).

## [2.1.11] - 2026-10-28

### Security

- Authlib 1.9.1 (CVE-2026-96760 critical, CVE-2026-114615/114616 high) and dnspython 2.9.0
  (CVE-2026-114605 high); both transitive, lock-only bump.

## [2.1.10] - 2026-10-20

### Security

- certifi 2026.10.19: drops emSign root CAs whose intermediate CA keys were compromised (critical).

### Changed

- Unify on Python 3.14 (requires-python, tooling, CI single-version matrix, router reusable workflows v0.10.5); cancel superseded PR runs; Dependabot no longer proposes Python minor jumps.

## [2.1.9] - 2026-10-20

### Security

- Update `mcp` to 1.30.0 to fix the open Dependabot advisory on `mcp` (fix version 1.30.0).

### Changed

- Updated Python dependencies: `ast-serialize` 0.13.1, `fastapi` 0.143.2, `librt` 0.16.0, `mypy` 2.4.0, `orjson` 3.13.0, `pydantic` 2.14.1, `pydantic-core` 2.50.1, `pydantic-settings` 2.16.0, `ruff` 0.17.1, `typer` 0.27.3, `typing-inspection` 0.4.4.
- Updated GitHub Actions: `setup-uv` to v10.3.0, `upload-artifact` to v7.0.2, `codeql-action` to v4.38.3.
- Updated reusable workflow pin to `genefoundry-router` v0.10.4.

## [2.1.8] - 2026-10-03

- Update PyJWT to 2.15.0 and the open grouped Python dependency targets.
- Refresh the pinned Python 3.14 base image, GitHub Actions, and router v0.9.3 reusable container workflows.


## [2.1.7] - 2026-09-18

Consolidated Dependabot maintenance release.

### Changed

- Updated dependencies: `pydantic` to 2.13.5, `typer` to 0.27.2, `ruff` to 0.16.8, `mypy` to 2.3.1.
- Updated GitHub Actions: `setup-uv` to v10.1.0 and `codeql-action` to v4.38.0.
- Updated reusable workflow pin to `genefoundry-router` v0.9.1.
- Configured Dependabot groups for `uv` and `github-actions` ecosystems.

## [2.1.6] - 2026-09-02

### Changed

- Deploy: declare the image's numeric uid:gid in docker/docker-compose.npm.yml so the fleet
  controller can deploy the service; a guard test keeps `user` out of the release Compose files.

## [2.1.5] - 2026-08-31

### Security

- Apply current Debian package upgrades in the prepared image, remediating the
  fixable HIGH findings in the production image scan.

### Changed

- Use `unless-stopped` for the production application restart policy.

## [2.1.4] - 2026-08-31

### Changed

- Pin both reusable container workflows to the authoritative router trusted-builder revision.

## [2.1.3] - 2026-08-10

Consolidated Dependabot maintenance release. No API, MCP or data-contract
behaviour change.

### Security

- Updated locked `cryptography` to 50.0.0, closing CVE-2026-69247 while
  retaining the fail-closed HIGH/CRITICAL image scan.

### Changed

- Updated Uvicorn to 0.52.1, Typer to 0.27.1, FastMCP to 3.4.6 and Ruff to
  the current 0.16.x release.
- Updated both CodeQL phases together to v4.37.6 and both reusable container
  workflows to reviewed router v0.7.4.

## [2.1.2] - 2026-07-30

The Docker base moves to Python 3.14. The migration [2.1.1] deliberately
deferred, landed as far as the fleet's own toolchain currently allows. No
runtime behaviour change.

### Changed

- **`docker/Dockerfile` is on `python:3.14-slim`** (`57cd7c3a`→`cea0e604`) in
  both the `builder` and `prepared` stages, and
  **`container-release.json`'s `data.image_allowlist` moves with it.** These two
  are inseparable: the base bump relocates the venv from
  `/opt/venv/lib/python3.12/…` to `…/python3.14/…`, so the three interpreter-
  versioned allowlist entries matched nothing, the router's OCI content
  inspector saw three unexplained files under a `data/` directory, and the
  container gate rejected the image. That is why the Dockerfile-only Dependabot
  PR (#33) was red, and sibling `mgi-link` hit the same wall live.

  Verified against the actually built image rather than assumed, by running the
  router's own `container_release.py inspect-oci` over the real OCI layout:
  the 3.12 allowlist returns `policy_violation` naming exactly those three
  denied paths; the 3.14 allowlist returns `pass` with all six entries matched.
- **CI now tests on the interpreter the image ships** —
  `.github/workflows/ci.yml` `python-version` `3.12`→`3.14`. The suite is green
  on 3.14 and on the declared 3.12 floor alike (285 tests, both).
- Added the `Programming Language :: Python :: 3.14` classifier.

### Notes

- **`requires-python` stays `>=3.12`, and with it ruff's `target-version =
  "py312"` and mypy's `python_version = "3.12"`.** Raising the floor to
  `>=3.14` is currently blocked *by the fleet's own container gate*, not by this
  package. The router's `_container-ci.yml` runs the caller repo's
  `uv lock --check` / `uv version` under a pinned `actions/setup-python` 3.12
  and a pinned `astral-sh/setup-uv` 0.8.7, and uv 0.8.7's managed-download index
  offers no stable 3.14 — only `3.14.0rc1`, which does not satisfy `>=3.14`. A
  lock declaring `>=3.14` therefore fails with
  `No interpreter found for Python >=3.14`, observed on a real run of this
  branch before the floor was reverted.

  Sibling `orphanet-link` appears to contradict this, but its `pyproject.toml`
  says `>=3.14` while its `uv.lock` still says `>=3.12` — the lock was never
  re-resolved, and uv 0.8.7's `uv lock --check` does not flag that drift. Its
  gate is green by accident and will turn red the next time anyone runs
  `uv lock` there. That state is deliberately not copied here.

  The three settings also have to agree with each other: at `py314` ruff
  rewrites `except (A, B):` to PEP 758 `except A, B:` and flags `UP043` on
  `AsyncGenerator[None, None]`, both of which are errors on 3.12 — so a `py314`
  target alongside a `>=3.12` floor would make the floor a lie.

  Once the router's container-CI pins move to a Python and a uv that know
  stable 3.14, the floor and both tool targets can be raised in one commit.
- `uv.lock`'s only change is this package's own version stamp. No dependency
  version moved, and every compiled dependency (`uvloop`, `watchfiles`, `caio`)
  already ships a cp314 wheel.

## [2.1.1] - 2026-07-30

### Added

- **Dependabot version updates are now configured** (`.github/dependabot.yml`).
  This repo had never carried one. Without a config Dependabot runs *security*
  updates only, which is why exactly one automated bump exists in the whole
  history (the `mcp` 1.28.1 security PR, #30) and why no version update had ever
  run for Python dependencies, pinned GitHub Actions, or the Docker base. Four
  ecosystems are now watched weekly (Monday, Europe/Berlin, staggered): `uv` at
  `/`, `github-actions` at `/`, `docker` and `docker-compose` at `/docker`.

### Changed

- **Swept the dependency drift the missing watcher hid** — 30 of 96 locked
  packages moved. Runtime: fastapi 0.136.3→0.141.1, uvicorn 0.49.0→0.52.0,
  mcp 1.28.1→1.29.0, fastmcp 3.4.4→3.4.5, typer 0.26.7→0.27.0,
  websockets 16.0→17.0, certifi 2026.5.20→2026.7.22 and 18 transitives.
  Dev: ruff 0.15.17→0.16.0, mypy 2.1.0→2.3.0, pytest 9.0.3→9.1.1,
  coverage 7.14.1→7.15.2. Declared `pyproject` floors are unchanged — this
  repo's convention is a permissive floor plus a major upper bound, not
  floor == locked.
- **The ruff rule set is pinned with `select` instead of `extend-select`.**
  ruff 0.16 grows its implicit default from 59 to 413 rules, so `extend-select`
  would have silently inherited ~350 unopted rules. The listed rules already
  superset ruff's pre-0.16 default (E4/E7/E9 + F), so enforced policy is
  unchanged; it is simply decided here rather than upstream.
- Bumped pinned GitHub Actions: `actions/checkout` v7.0.0→v7.0.1 (and
  v6.0.3→v7.0.1 in `container-security.yml`, the one workflow left behind),
  `actions/setup-python` v6→v7.0.0, `astral-sh/setup-uv` v8.2.0→v9.0.0.
- Refreshed the digest-pinned Docker base within the 3.12 line
  (`python:3.12-slim` `423ed6ab`→`57cd7c3a`), picking up the rebuilt Debian
  layer. The fleet's 3.14 base is deliberately *not* adopted: `requires-python`,
  the ruff/mypy targets, the CI matrix and `container-release.json`'s image
  allowlist all hard-code 3.12, so changing lines is a migration, not a bump.

### Fixed

- **`github/codeql-action` was pinned to a tag object, not a commit.**
  `ed410739…`, commented `# v4`, is the annotated tag object for the floating
  `v4` tag (dereferencing to v4.35.3) — a form Dependabot cannot track.
  Repinned to the commit `f205ea1c…` `# v4.37.4`.
- `CITATION.cff` had drifted to `2.0.6` while the package was at `2.1.0`; it now
  tracks the released version again.

## [2.1.0] - 2026-07-15

### Changed

- Re-vendored the behaviour conformance gate from genefoundry-router `56db958`
  (`docs/conformance/behaviour.py` blob `c69801687`) so live MCP contract checks
  treat not-found example probes as inconclusive and keep empty auxiliary objects from hiding counted rows.

### Fixed

- **Versioned accessions now resolve (issue #26, HIGH).** `resolve_gene_by_xref` with a
  version-suffixed id — `ENSG00000012048.23`, `NM_000546.6`, the form VEP / GENCODE and
  every clinical report emit — returned a bare `not_found`, indistinguishable from a gene
  that does not exist. Reverse cross-reference matching is now version-insensitive in both
  directions (the caller's version and HGNC's own may differ), so a versioned id resolves
  to the same gene as the unversioned form.
- **MANE Select transcripts round-trip (issue #26, MEDIUM).** The MANE Select transcript the
  server itself emits (`ENST…` / `NM_…`) could not be resolved back to its gene:
  `source='mane_select'` was rejected outright, and the transcript is often not the gene's
  primary `refseq_accession`. `mane_select` is now an accepted source, and a MANE transcript
  labelled `refseq`/`ensembl` falls back to the MANE index.
- **A malformed HGNC id is `invalid_input`, not `not_found` (issue #26, LOW).** `HGNC:abc`
  now returns `invalid_input` naming the expected `HGNC:<digits>` shape, so a botched
  identifier is no longer indistinguishable from a gene that does not exist.
- **A mistyped argument names the type, not a phantom range (issue #26, LOW).**
  `search_genes(limit='ten')` reported "must be between 1 and 200" (a range error for a
  value that is not a number); it now reports "must be an integer".
- **The promised did-you-mean is returned (issue #26, LOW).** An unknown
  `get_gene_cross_references` `databases` key now surfaces the `did_you_mean` field the tool
  description advertises (drawn from the closed cross-reference vocabulary).
- **`get_gene` `standard` and `full` are no longer identical (issue #26, LOW).** `full` now
  additionally carries the record's internal provenance fields (`uuid`, `location_sortable`)
  that `standard` omits, so escalating `standard`→`full` returns genuinely more.

### Changed

- **Every error envelope now sets the MCP `isError: true` flag** (Response-Envelope Standard
  v1). A returned error carried `success: false` but protocol `isError: false`, so a client
  branching on `isError` saw a successful call; errors now return a
  `ToolResult(is_error=True)` carrying the same structured envelope.
- **`error_code` is closed to the six-value enum** (`invalid_input`, `not_found`,
  `ambiguous_query`, `upstream_unavailable`, `rate_limited`, `internal`). `data_unavailable`
  now maps to `upstream_unavailable` and `internal_error` to `internal`.
- **Tool inputs are fully documented (Tool-Schema Documentation Standard v1).** Every required
  and array parameter carries `examples`, and the reverse-lookup `source` advertises its
  canonical closed vocabulary as an `enum` (the runtime still accepts synonyms as a superset).
- **The published tool surface shrank ~35% (Tool-Surface Budget Standard v1):**
  `outputSchema` is suppressed (`output_schema=None`, ~2,838t vs ~4,378t; `structuredContent`
  is unaffected) and input schemas are no longer dereferenced.

### CI

- Vendored the Behaviour Conformance v1 gate (`tests/conformance/behaviour.py` +
  `test_behaviour_v1.py`, byte-identical from `genefoundry-router`) and wired the behaviour
  probe step into `.github/workflows/conformance.yml`. The gate reports CONFORMANT (0 fail,
  0 UNGATED).

## [2.0.6] - 2026-07-14

### Changed

- **The NPM deployment pulls the released image instead of building from source.**
  `docker/docker-compose.npm.yml` carried `build:`, so a deploy rebuilt the image on the
  server even though CI had already published an attested, digest-addressable image to
  GHCR — the released image was never consumed. It now requires `HGNC_LINK_IMAGE` pinned
  to a digest and fails closed when it is unset. The build-only `HGNC_LINK_GIT_SHA` /
  `HGNC_LINK_BUILT_AT` args went with the `build:` block; the released image already
  carries that provenance, stamped by CI. Nothing else in the overlay changed:
  `container_name` (NPM routes to it), the Compose project name (it names the volumes),
  the healthcheck and its long first-boot `start_period`, networks and the `hgnc-data`
  volume are all preserved, so the deployed topology and the ~73MB SQLite index it
  carries are untouched.

## [2.0.5] - 2026-07-13

### Build

- Re-pin the central container CI and release callers to the fixed GeneFoundry
  release standard (`86b11f7`), which states the declared data contract in the
  signed release evidence. Previously the reusable workflow hardcoded a
  `data-independent` contract and `data_requirements: {"mode":"none"}`, so this
  service published a signed manifest claiming it bound to no data at all while
  its configuration declares `data-bound` / `upstream-live`. The signed manifest
  now states the real `upstream-live` mode, release tag, and digest, and carries
  `reproducible_rollback: false`. No runtime or MCP surface changes. Research use
  only; not for clinical decision support.

## [2.0.4] - 2026-07-13

### Build

- Re-pin the central container CI and release callers to the fixed GeneFoundry
  release standard (`58d011d`), which corrects seven latent defects in the
  reusable workflows. No runtime or MCP surface changes. Research use only; not
  for clinical decision support.

## [2.0.3] - 2026-07-13

### Security

- Adopt the GeneFoundry router container-release standard with SHA-pinned
  reusable CI/release callers, typed release configuration, digest-only
  production Compose, complete OCI labels, and code-only image content policy.

## [2.0.2] - 2026-07-11

### Security

- Guard the FastMCP-core not-found reflection surface. FastMCP core reflected the
  caller's own requested tool name / resource URI / prompt name (with any
  control/zero-width/bidi/NUL code points) back to the caller and to logs BEFORE
  backend middleware ran. A new `notfound_guard` adds a registry preflight for
  unknown tools (fixed name-free `not_found` envelope, no `_meta.tool` echo), a
  fixed URI-free `on_read_resource` boundary, an outermost protocol-handler
  backstop (unknown-tool return path + unknown-prompt / malformed-URI dispatch),
  and a marker-based log-scrub filter on the FastMCP/MCP-SDK source loggers and
  their Rich handlers. Fixed constants only; no success/error envelope schema
  changed. Research use only.

## [2.0.1] - 2026-07-11

### Security

- Defense in depth: caller-visible error messages and structured fields
  (`candidates`/`withdrawn_status`/`replaced_by`/`field`/`allowed_values`/`hint`)
  are built from fixed/validated values (no exception or upstream prose) and
  sanitized of control/zero-width/bidi/NUL code points; batch rows and
  `next_commands` validate identifiers; the local DB path and decode failures are
  no longer echoed or logged raw. Research use only.

## [2.0.0] - 2026-07-10

### Security

- Enforce exact configurable Host and Origin allowlists across every HTTP
  route, with safe loopback defaults, wildcard rejection, explicit production
  proxy hosts, and native FastMCP protection in depth. FastMCP is upgraded to
  3.4.4 while preserving structured argument-validation error envelopes.

### Changed (BREAKING)

- Host and Origin admission is now default-deny outside the configured
  loopback values. Non-loopback and reverse-proxy deployments must list their
  exact public names in `HGNC_LINK_ALLOWED_HOSTS` and browser origins, when
  used, in `HGNC_LINK_ALLOWED_ORIGINS`.

## [1.1.0] - 2026-07-10

### Added

- Emit `_meta.unsafe_for_clinical_use: true` on every tool response (success
  and error, at all `response_mode`s) per the fleet-wide Response-Envelope
  Standard v1 disclaimer-standardization decision (2026-07-03). Additive
  only — no envelope restructure, no version bump. The full research-use
  disclaimer text, citation, and HGNC release still live once in
  `get_server_capabilities`.

### Security

- Adopt the GeneFoundry Container & Deployment Hardening Standard v1: digest-pinned
  base image, `.dockerignore`, read-only rootfs + tmpfs scratch + writable data
  volume, `cap_drop: ALL`, `no-new-privileges`, `init`, mem/cpu/pids limits across
  the base compose, a new expose-only `docker-compose.prod.yml`, and a CI container
  scan + SBOM workflow (Trivy).

### Fixed

- Hardened ingest downloads with rejected redirects, configurable size and time
  limits, atomic replacement, and preservation of the previous valid artifact
  on transfer failure.

## [1.0.0] - 2026-06-15

### Breaking — GeneFoundry Tool-Naming Standard v1

Adopted the GeneFoundry Tool-Naming & Normalization Standard v1 so this server
composes cleanly behind `genefoundry-router` (see berntpopp/hgnc-link#1). Leaf
tool names stay **unprefixed**; the canonical gateway **namespace token** is
`hgnc` (tools surface as `hgnc_<tool>` once federated).

- **Renamed tool `lookup_by_xref` → `resolve_gene_by_xref`.** `lookup` is a
  non-canonical verb under Standard v1 (rule 2: `lookup → get`/`resolve`); the
  canonical verb set is `get | search | list | resolve | find | compare |
  compute`. This is a reverse identifier resolution (external id → HGNC gene),
  so `resolve_*` fits. **No deprecation alias is provided** (rule 7).

  **Migration:** replace any call to `lookup_by_xref(source=, value=,
  response_mode=)` with `resolve_gene_by_xref(source=, value=, response_mode=)`.
  Arguments and behaviour are unchanged.

The other eight tools were already compliant (unprefixed, `verb_noun`,
canonical verb, ≤ 50 chars, domain-tagged, fleet-canon `response_mode`/`limit`/
`offset` args), so no further renames were needed.

### Added (Tool-Naming Standard v1)
- CI guard `tests/unit/test_tool_names.py` asserting every registered tool name
  matches `^[a-z0-9_]{1,50}$`, starts with a canonical verb, and does not
  self-prefix the `hgnc` namespace token.
- README documents the `serverInfo.name` (`hgnc-link`) and the canonical gateway
  namespace token (`hgnc`).

### Changed (excellence pass v2 — live-assessment residual gaps)
- **`get_gene_cross_references` `response_mode` tiers are now meaningful.** The
  tool previously returned every populated xref in every mode (so `response_mode`
  was inert). Now `minimal` = NCBI + Ensembl ids; `compact` (default) = the
  high-value set (NCBI, Ensembl, UniProt, RefSeq, MANE Select, OMIM, CCDS) — which
  **includes** the MANE/UniProt/OMIM fields a prior report found missing;
  `standard`/`full` = every populated field. An explicit `databases=` filter still
  overrides the tier. The chosen tier is echoed as `response_mode`.
- **`get_gene_group` paginates.** Members are now globally symbol-ordered (resolved
  in SQL) and sliced by `limit` + a new `offset`; the response carries `offset`,
  `limit`, `truncated`, and `next_offset`, and — when truncated — a `next_commands`
  entry that fetches the next page. Pagination partitions the membership with no
  overlaps or skips.

### Added (excellence pass v2)
- **`resolve_symbols_batch.queries` is schema-capped at `maxItems:200`** for
  client-side parity with `search_genes.limit` / `get_gene_group.limit`; the
  server-side cap remains as a backstop and array-length violations now report
  "must have between 0 and 200 items".
- **Capabilities document three contracts that were previously implicit:**
  `cross_reference_tiers` (the per-mode field sets), `argument_alias_policy`
  (aliases are server-side synonyms; schema-strict clients use the canonical
  parameter; unknown names get a did-you-mean), and `search_semantics`
  (`search_genes` is nomenclature-only — no disease/phenotype matching). The last
  two are surfaced in the light capabilities summary.
- Regression tests locking the ambiguous-`resolve_symbol` → `ambiguous_query`
  contract, withdrawn/merged redirects through `resolve_symbol` (symbol and id
  forms), the `databases=` synonym/reject behavior, and build-provenance
  propagation into the capabilities surface — closing the live re-run's coverage
  gaps so they cannot silently regress.

### Fixed
- **`resolve_symbol` no longer breaks on ambiguity.** An alias shared by several
  genes now returns a structured `ambiguous_query` error with the candidate list
  and `next_commands` to each candidate — identical to `get_gene` /
  `get_gene_cross_references` — instead of emitting a success payload with a null
  `hgnc_id` that strict MCP clients reject as an output-validation error. Schema
  identity fields are nullable as defense-in-depth.
- **`get_gene_cross_references` `databases` filter is forgiving and loud.** It
  accepts friendly labels/synonyms (`mane`, `ncbi`, `mim`, …) as well as field
  keys, and rejects an unknown key with `invalid_input` + did-you-mean instead of
  the silent `database_count:0, success:true` that looked like missing data.
- **Invalid argument *values* report the valid range/enum.** `search_genes`
  `limit` out of range and `get_gene` `response_mode` typos now say
  "must be between 1 and 200" / "must be one of: minimal, compact, standard, full"
  with the constraint in `allowed_values`, rather than listing argument names.

### Changed
- **`resolve_symbol` honors `response_mode`** (minimal/compact/standard/full now
  differ) and drops the self-duplicating `candidates` array on success (~40%
  lighter); cross-tier alternatives surface as a lean `other_matches` list.
- **`resolve_symbols_batch`** returns each ambiguous query inline
  (`ambiguous:true` + candidates) so one ambiguity never blocks the batch.
- Capabilities document the single-tool-vs-batch `ambiguity_contract` and the
  `cross_reference_filter_synonyms`.

### Added
- Cross-tool hints: an external id (ENSG / UniProt / RefSeq) thrown at
  `resolve_symbol` / `resolve_symbols_batch` now suggests `resolve_gene_by_xref`.
- Build provenance (`git_sha`, `built_at`) resolves from `.git` in a checkout and
  from Docker build args in production, so a running server can report its build.

## [0.1.0] - 2026-06-12

Initial release.

### Added
- MCP + HTTP server (`unified` / `http` / `stdio` transports) backed by a local
  SQLite index built from the HGNC bulk dumps (`hgnc_complete_set.json` +
  `withdrawn.txt`).
- `hgnc-link-data` CLI (`build` / `refresh` / `status`) — the cron entry point —
  with conditional (ETag/Last-Modified) download and atomic rebuild.
- Tools: `get_server_capabilities`, `get_hgnc_diagnostics`, `resolve_symbol`,
  `resolve_symbols_batch`, `get_gene`, `search_genes`,
  `get_gene_cross_references`, `lookup_by_xref`, `get_gene_group`.
- Resolution cascade (HGNC ID → current → previous → alias → withdrawn redirect)
  with `match_type` provenance, ambiguity surfacing, and `HGNC:NNNN`⇄`NNNN`
  normalization.
- Typed error envelope, `{tool, arguments}` chaining via `_meta.next_commands`,
  argument-alias middleware, response-mode shaping, and `hgnc://` discovery
  resources.
- Optional live `rest.genenames.org` fallback (`api/client.py`).
- Docker image + compose, crontab / systemd timer deployment docs, full unit
  test suite (network-free, fixture-backed) and opt-in live integration tests.
