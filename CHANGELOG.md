# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Security

- The private API key is attached only to requests for the
  `ROBOFLOW_API_URL` host. Export downloads used to append it to every
  URL, sending it to the storage host or to any host a model passed as
  `download_url`.
- Model-supplied ids can no longer traverse API paths. `..`, `/`, `?`
  and `#` in a project, version or image id let httpx resolve a request
  into another workspace (past `ROBOFLOW_MCP_WORKSPACE_ALLOWLIST`) or onto
  another endpoint.
- `ROBOFLOW_MCP_MODE=readonly`, the default, now refuses every write.
  Tag adds, image uploads and annotation uploads used to run in it.
- Path uploads open the approved file without following symlinks and
  read only up to `ROBOFLOW_MCP_MAX_UPLOAD_BYTES`, so a symlink swapped
  in after the path check can't pull in a file from outside the upload
  roots.
- Export downloads run the SSRF guard on every redirect hop.
- The SSRF guard also refuses addresses that aren't globally routable,
  such as CGNAT 100.64.0.0/10, home of Alibaba Cloud's metadata service.
- Refreshed the flagged packages in `uv.lock` to clear pip-audit
  advisories: Pillow 13.0.0, mcp 1.30.0, PyJWT 2.15.1, cryptography
  51.0.1, certifi, urllib3 and dev tools. Pillow 13 needs Python 3.11+,
  so Python 3.10 installs still resolve Pillow 12.3.0.

### Fixed

- `roboflow_upload_annotation` sends the annotation file name Roboflow
  reads the format from (`annotation.coco.json`, `annotation.txt`,
  `annotation.xml`, `annotation.createml.json`) and puts `labelmap` in
  the JSON body. It used to send format words, so Roboflow couldn't tell
  the formats apart.
- `roboflow_delete_image` calls Roboflow's documented endpoint,
  `DELETE /{ws}/{project}/images` with `{"images": [id]}`.
- `roboflow_download_export` follows the redirect Roboflow's export
  link answers with, keeps signed query strings intact, and maps error
  statuses to typed errors instead of crashing with `ResponseNotRead`.
  It streams into `<zip>.part` and replaces the zip only when complete,
  so a failed re-download no longer deletes the export already on disk.
- The circuit breaker no longer counts 4xx responses (400, 409, 422...)
  as server failures; any answer below 500 resets it. A failed request
  after the cooldown reopens it at once instead of allowing another
  `threshold` failures.
- The Docker image starts: its virtualenv is now built on the same
  Python (Debian 12's 3.11) the distroless runtime ships. Images up to
  0.4.0 fail to start. A CI job now builds the image and checks the
  server answers `initialize`.
- The docs match the code (architecture, threat model, tool scopes,
  audit-log fields, README configuration).

### Changed

- Export formats use Roboflow's ids: `voc` and `yolov5pytorch` replace
  `pascal-voc` and `yolov5`, which Roboflow rejects.
- `roboflow_create_version` needs `ROBOFLOW_MCP_MODE=full`, as the docs
  always said; it used to run in `curate`.
- `roboflow_upload_annotation` takes `labelmap` as an object mapping
  class ids to names (e.g. `{"0": "widget"}`) instead of a string.
- Workspace, project, version and image ids must be single path
  segments of letters, digits, `.`, `_` and `-` (not starting with `.`);
  anything else is refused with a `ValueError` before any request.
- Example data uses neutral placeholder names (`acme` / `widgets`).

### Removed

- `roboflow_add_reviewed_to_dataset`, with the `ROBOFLOW_SESSION_COOKIE`
  and `ROBOFLOW_APP_URL` settings and `RoboflowClient.request_app_session`.
  It replayed a private app.roboflow.com endpoint, reverse-engineered from
  the web app, with a browser session cookie: a full-account credential
  on an undocumented contract that could break at any time. Use
  Roboflow's web app or its own MCP server to add reviewed jobs to the
  dataset; `roboflow_list_annotation_jobs` still flags which are ready.
- The `[sdk]` extra. Nothing imports the Roboflow SDK; dropping it
  removes 15 packages from the lockfile.

## [0.4.0] - 2026-07-13

### Added — annotation jobs

- **`roboflow_list_annotation_jobs`** — read the Annotate-tab job queues
  (labeling / review progress per job, `ready_to_add` flag) via
  `GET /{ws}/{project}/jobs`.
- **`roboflow_add_reviewed_to_dataset`** — move fully-reviewed
  annotation-job images into the dataset with global train/valid/test
  ratios (default 70/20/10). Destructive: requires `confirm="yes"` and
  curate/full mode. Roboflow has no public API for this action, so the
  tool replays the web app's internal
  `POST /datasets/addImagesFromJobToDataset` endpoint and requires
  `ROBOFLOW_SESSION_COOKIE` (a logged-in app.roboflow.com browser
  session). Aborts on the first response that misses the expected
  contract; re-runs resume where it stopped.
- `ROBOFLOW_SESSION_COOKIE` / `ROBOFLOW_APP_URL` settings and
  `RoboflowClient.request_app_session` — session-cookie transport for
  internal app endpoints. The cookie is scrubbed from logs like the API
  key, never injected into query params, and the app host is held to
  the same TLS requirement as the API host.

### Fixed

- Project / version models no longer reject Roboflow's fractional
  epoch `created` / `updated` timestamps (e.g. `1719951708.882`), which
  made `roboflow_get_project` fail against real workspaces.

### Security

- Refreshed `uv.lock` (`uv lock --upgrade`) to clear 37 pip-audit
  advisories across 12 packages accumulated since v0.3.0 (pillow,
  cryptography, starlette, pyjwt, urllib3, python-multipart,
  pydantic-settings, msgpack, click, idna, pip, vcrpy).

## [0.3.0] - 2026-04-16

### Added — ingestion tools (13 new tools, 20 total)

- **`roboflow_upload_image`** — upload a single image from URL / local
  path / inline base64. Every mode runs through the SSRF + path +
  image guards before the multipart POST.
- **`roboflow_upload_images_batch`** — concurrent upload with
  configurable concurrency (1–16). Partial-failure tolerant.
- **`roboflow_delete_image`** — destructive; requires `confirm="yes"`.
- **`roboflow_upload_annotation`** — attach COCO, YOLO, Pascal VOC,
  CreateML, or Roboflow JSON annotations to an existing image.
- **`roboflow_get_image`** — read one image's metadata.
- **`roboflow_list_image_batches`** — enumerate upload batches.
- **`roboflow_get_project`** — read project-level metadata.
- **`roboflow_list_versions`** — enumerate dataset versions.
- **`roboflow_get_version`** — read one version.
- **`roboflow_create_version`** — kick off async generation
  (quota-heavy, destructive-of-quota, requires `confirm="yes"`).
- **`roboflow_get_version_generation_status`** — poll an async
  generation without blocking inside the tool call.
- **`roboflow_export_version`** — fetch a signed download URL for a
  generated version in a specific format.
- **`roboflow_delete_version`** — destructive; requires `confirm="yes"`.
- **`roboflow_download_export`** — stream an export zip to disk
  (destructive-to-fs, requires `confirm="yes"` and
  `ROBOFLOW_MCP_ENABLE_DOWNLOADS=true`).

### Added — first MCP Resource

- **`roboflow://workspace/{ws}/projects/{project}/versions/{version}`**
  — Markdown summary of a dataset version (classes, splits,
  preprocessing, augmentation). Sets the pattern for workspace and
  workflow resources in later releases.

### Added — safety primitives (new `src/roboflow_mcp/safety/` modules)

- **`urlguard.py`** — SSRF defense: scheme allowlist, IP-range
  blocklist (RFC1918 / loopback / link-local / metadata / multicast /
  reserved / unspecified), DNS resolve before connect, 25 MiB / 30 s
  streaming caps. Residual DNS-rebinding window documented;
  full mitigation (pinned-IP transport) deferred to v0.5.
- **`paths.py`** — path-traversal defense: rejects symlinks,
  `Path.resolve(strict=True)`, must live under one of
  `ROBOFLOW_MCP_UPLOAD_ROOTS`.
- **`imageguard.py`** — image-content validation: Pillow
  `verify()+load()`, MIME whitelist (JPEG/PNG/WebP/BMP/TIFF/GIF),
  dimension + size caps, decompression-bomb guard via
  `Image.MAX_IMAGE_PIXELS = 100_000_000`. Subprocess isolation
  deferred to v0.4.
- **`models/io.py`** — `ImageSource` discriminated pydantic union
  (URL / path / base64), `resolve_source()` orchestrates all three
  guards.

### Added — client capabilities

- `RoboflowClient.request_multipart()` — multipart POST helper, **retry
  disabled** because uploads aren't idempotent.
- `RoboflowClient.stream_to_file()` — streaming GET for exports;
  auto-deletes a partial file on error.

### Added — config (new env vars)

- `ROBOFLOW_MCP_UPLOAD_ROOTS` — CSV of allowed upload roots.
- `ROBOFLOW_MCP_MAX_UPLOAD_BYTES` — per-file cap (default 25 MiB).
- `ROBOFLOW_MCP_EXPORT_CACHE_DIR` — zip destination (default
  `~/.cache/roboflow-mcp`).
- `ROBOFLOW_MCP_ENABLE_DOWNLOADS` — hard off-switch for
  `roboflow_download_export`.

### Added — distribution

- **Multi-arch Docker image** at `ghcr.io/mayankd409/mcp-server-roboflow`
  (`linux/amd64` + `linux/arm64`), built on every release tag via
  `docker/build-push-action`, distroless-python runtime, Trivy-scanned
  with HIGH/CRITICAL as a failure gate.
- New `Dockerfile` (multi-stage: `python:3.12-slim` builder →
  `gcr.io/distroless/python3-debian12:nonroot` runtime) and
  `.dockerignore`.
- Three example scripts under `examples/`:
  - `curate_dataset.py` — tag-based curation workflow
  - `upload_and_annotate.py` — local-path upload + YOLO annotation
  - `export_and_train_prep.py` — async version generation → export →
    download → extract end-to-end

### Added — test infrastructure

- New `tests/redteam/` markers for adversarial-input fixtures.
- `hypothesis` added to `[dev]` extras (ready for property-based
  fuzzing of the safety guards).
- `roboflow>=1.1` added as a `[sdk]` optional extra, lazy-imported
  only inside `roboflow_download_export` for zip-unpacking quirks.
- `Pillow>=10.3` added to runtime deps (image content validation).

### Changed

- `RoboflowSettings` now includes the v0.3 ingestion fields
  (`upload_roots`, `max_upload_bytes`, `export_cache_dir`,
  `enable_downloads`). All are opt-in with safe defaults.
- `server.py` registers the v0.3 tool domains + version resource.
- `docs/HARDENING.md` extended with upload-root and download-cache
  operator guidance; `docs/SECURITY_MODEL.md` updated to cite the
  T3/T4/T8 mitigations now in code.
- `docs/TOOLS.md` rewritten to cover all 20 tools + the first resource.

### Security

- Closes threats T3 (SSRF on URL uploads), T4 (path traversal on local
  uploads), T8 (malformed-image exploits) from `docs/SECURITY_MODEL.md`
  as best-case mitigations given the residual DNS-rebinding window
  (full close in v0.5) and inline (not subprocess-isolated) PIL
  validation (subprocess in v0.4).
- Zip-slip guard on `roboflow_download_export(extract=True)`.
- Destructive-ops gating + dry-run + audit log extended to every new
  tool.

## [0.2.1] - unreleased (prep for v0.3)

### Changed
- CI: every GitHub Actions `uses:` is now pinned to a full 40-character
  commit SHA with a trailing version comment. Hardens against re-tag
  supply-chain attacks (see the `tj-actions/changed-files` March 2025
  incident). Dependabot continues to bump these weekly. Two
  intentional exceptions (rolling `pypa/gh-action-pypi-publish@release/v1`
  per PyPA guidance; reusable workflow
  `slsa-framework/slsa-github-generator@v2.0.0` per SLSA guidance) are
  documented inline and in `docs/CI_PINS.md`.
- CI: bumped `actions/upload-artifact` v4→v5 and `actions/download-artifact`
  v4→v5 to get Node.js 24 runtime ahead of the September 16 2026 Node 20
  removal on GitHub-hosted runners.

### Added
- `docs/CI_PINS.md` — pinning rationale, format, exceptions, and the
  two v0.2-release lessons (branch-protection context drift on job
  renames, and `packages-dir` purity for the PyPI publisher).

## [0.2.0] - 2026-04-16

### Added
- **Capability model** (`ROBOFLOW_MCP_MODE`): three scopes — `readonly`
  (default), `curate`, `full`. Destructive tools refuse to run in
  `readonly` and require a literal `confirm="yes"` argument even in
  `curate`/`full`. Implemented via `@destructive` decorator in
  `src/roboflow_mcp/guards.py`.
- **Tool allow/deny lists**: `ROBOFLOW_MCP_ALLOW_TOOLS` and
  `ROBOFLOW_MCP_DENY_TOOLS` (both CSV). Tools excluded by these lists
  aren't registered at all and don't appear in `list_tools` responses.
- **Workspace allowlist** (`ROBOFLOW_MCP_WORKSPACE_ALLOWLIST`, CSV): any
  tool arg whose workspace isn't listed raises `ToolDisabledError` before
  any HTTP call, guarding against cross-workspace data bleed.
- **Dry-run preview**: every v0.1 tool now accepts `dry_run=True` and
  returns the prepared HTTP request (method, path, params with `api_key`
  redacted, body) without calling the Roboflow API.
- **JSONL audit log** (`src/roboflow_mcp/audit.py`): one line per tool
  call to the path in `ROBOFLOW_MCP_AUDIT_LOG` (stderr if unset). Records
  `ts`, `tool`, `mode`, `workspace`, sha256 `args_hash`, `outcome`,
  `http_status`, `duration_ms`, `error_class`. Raw arguments are never
  written — only the 16-char hash prefix.
- **Client-side quotas**: two-window token bucket (60 req/min, 1000 req/hr
  by default) raises `QuotaExceededError` with a `retry_after` hint.
  Configurable via `ROBOFLOW_MCP_RATE_LIMIT_PER_MINUTE` and
  `ROBOFLOW_MCP_RATE_LIMIT_PER_HOUR`.
- **Circuit breaker**: opens after 5 consecutive 5xx responses (default),
  stays open for 30 s, then allows a single probe. 4xx caller errors
  don't trip the breaker. Tunable via
  `ROBOFLOW_MCP_CIRCUIT_BREAKER_THRESHOLD` and `_COOLDOWN`.
- **Strict TLS**: `ROBOFLOW_API_URL` must start with `https://`. Plain
  HTTP is rejected unless `ROBOFLOW_MCP_ALLOW_INSECURE=1` is set for dev
  against a trusted local proxy.
- **Prompt-injection envelope**: new `roboflow_mcp.safety.sanitize_untrusted`
  helper wraps Roboflow-origin strings as `{"untrusted": "...", "truncated": bool}`
  with an 8 KiB byte cap so MCP clients render them as data rather than
  instructions.
- **Input bounds**: `validate_bounds` (guards.py) and configurable
  `ROBOFLOW_MCP_MAX_STRING_LENGTH` (default 4096) /
  `ROBOFLOW_MCP_MAX_LIST_LENGTH` (default 1000) enforced on every v0.1
  tool's inputs before the HTTP call.
- **PyPI Trusted Publisher** (OIDC): pushing a `v*.*.*` tag publishes to
  PyPI in the same workflow that creates the GitHub Release. No API token
  lives in the repo.
- **SLSA-3 provenance + Sigstore signing + CycloneDX SBOM** attached to
  every GitHub Release.
- **Cross-platform CI**: macOS and Windows matrices at Python 3.12
  alongside the existing Linux × Python {3.10, 3.11, 3.12, 3.13} matrix.
- **Security scans in CI**: `bandit`, `pip-audit`, `gitleaks`, and a
  separate **CodeQL** workflow (push + PR + weekly cron).
- Docs: `docs/SECURITY_MODEL.md` (11-threat table), `docs/HARDENING.md`
  (operator configuration guide), `docs/INSTALL.md` (install snippets for
  Claude Code, Claude Desktop, Cursor, Continue, Windsurf, Zed, VS Code).
- `SECURITY.md` expanded with GitHub private vulnerability reporting link,
  72 h ack SLA, 90-day coordinated-disclosure window, and supply-chain
  posture.

### Changed
- **Secret scrubber is now structured** (`src/roboflow_mcp/logging.py`).
  It covers 20+ leak vectors: query params, Authorization / X-Api-Key /
  X-Auth-Token headers (Bearer/Token/literal schemes, mixed casing), JSON
  bodies with `api_key` / `apiKey` / `auth_token` keys, Python dict
  repr output, and literal secrets from the config. Tested against a
  leak-vector fixture that new cases should be added to.
- `__version__` is now read from installed package metadata via
  `importlib.metadata.version("mcp-server-roboflow")`; a single bump in
  `pyproject.toml` is authoritative.
- `RoboflowSettings` defaults `mode=readonly`, which means the v0.1
  destructive tools (`roboflow_remove_image_tags`,
  `roboflow_set_image_tags`) now require explicit opt-in before they can
  be called. This is a **breaking change** in behaviour — not signature —
  for existing deployments that relied on destructive ops working by
  default.
- `build_server` accepts an optional `audit` parameter so tests can swap
  in an in-memory `AuditLogger`; production callers keep the default
  behaviour.
- `docs/RELEASING.md` reflects the single-source-of-version + Trusted
  Publisher wiring; the old "not yet wired up" TODO section is gone.

### Removed
- `roboflow>=1.1` is no longer a runtime dependency (nothing imported
  it). It will return as an optional `[sdk]` extra when the v0.3 dataset
  download tooling needs it.

### Security
- See `docs/SECURITY_MODEL.md` for the mapping from threats to
  mitigations. This release closes T2 (key exfil), T5 (over-permissioned
  tool invocation), T6 (tool poisoning), T7 (rate-limit / denial-of-wallet),
  T9 (cross-workspace bleed), T10 (supply-chain), and T11 (cleartext
  credentials). T3/T4/T8 are deferred to v0.3 when upload tools land; T1
  has a partial mitigation via `sanitize_untrusted` and becomes
  load-bearing in v0.3+.

## [0.1.1] - 2026-04-15

### Fixed
- Release workflow: restrict attached assets to `*.whl` and `*.tar.gz` so the
  `.gitignore` `uv build` writes into `dist/` is no longer uploaded to the
  GitHub Release.

### Changed
- `docs/RELEASING.md` now documents the AA (add/add) conflicts that appear
  on the `main` -> `develop` back-merge and shows the one-liner that
  resolves them by taking main's side.

## [0.1.0] - 2026-04-15

First public release. The server is usable end to end for dataset curation
against a real Roboflow workspace.

### Added
- Project scaffold with Git Flow branching, CI across Python 3.10-3.13,
  issue and PR templates, contributor docs, and the Apache-2.0 license.
- Foundation layer: typed errors (`RoboflowMCPError` and friends), env-driven
  settings with `SecretStr` masking, a secret-scrubbing log formatter, an
  async Roboflow HTTP client with auto-auth and exponential-backoff retry,
  and a FastMCP server skeleton.
- Workspace tools `roboflow_get_workspace` and `roboflow_list_projects`.
  Both wrap `GET /{workspace}`, honour `ROBOFLOW_WORKSPACE` as a default,
  and return typed pydantic models.
- Image search and tagging: `roboflow_search_images` with `tag`,
  `class_name`, and semantic `prompt` filters, plus
  `roboflow_add_image_tags`, `roboflow_remove_image_tags`, and
  `roboflow_set_image_tags`. Enough for the full "find, tag, find again"
  workflow that drives tag-based dataset curation.

### Fixed
- `ImageSummary.created` now accepts an int or a string. Roboflow's docs
  claim the field is a string, but the live search endpoint returns a
  Unix-millisecond int (e.g. `1715286185986`). Caught against a real
  workspace during v0.1 verification.

[Unreleased]: https://github.com/MayankD409/Roboflow-MCP-Server/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/MayankD409/Roboflow-MCP-Server/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/MayankD409/Roboflow-MCP-Server/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/MayankD409/Roboflow-MCP-Server/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/MayankD409/Roboflow-MCP-Server/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/MayankD409/Roboflow-MCP-Server/releases/tag/v0.1.0
