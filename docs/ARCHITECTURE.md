# Architecture

A short map of how the server is put together. Keep this document updated when
you change a layer.

## Layers

```
+----------------------------------+
| MCP client (Claude Code, ...)    |
+----------------+-----------------+
                 | stdio (JSON-RPC)
+----------------v-----------------+
| server.py  (FastMCP application) |   tool registration, lifecycle
+----------------+-----------------+
                 |
+----------------v-----------------+
| tools/  (one file per domain)    |   input checks, mode gates, pydantic I/O
| guards.py, safety/               |   (guards.py, safety/ do the checking)
+----------------+-----------------+
                 |
+----------------v-----------------+
| client.py (httpx)                |   auth, quotas, retries, circuit breaker
+----------------+-----------------+
                 |
+----------------v-----------------+
| Roboflow public API              |
+----------------------------------+
```

## Principles

- **Tools are thin.** A tool function validates input, calls the client, and
  shapes the response. The batch upload (a fan-out) and the annotation-job
  split planner are the two places with real logic.
- **One domain per file.** `workspace.py`, `project.py`, `image.py`, etc.
  Easier to review, easier for contributors to find their way.
- **Pydantic at the edges.** Inputs and outputs are pydantic models so JSON
  Schema falls out for free and MCP clients get proper type hints.
- **No globals.** The httpx client and settings are created once in `server.py`
  and passed into tool registration. Tests can swap them cleanly.
- **Secrets never log.** `config.py` masks the API key on repr and in log
  formatters. Anything that might echo a header goes through the scrubber.

## Where things live

| Path | What |
|---|---|
| `src/roboflow_mcp/server.py` | FastMCP app, `main()` entry point |
| `src/roboflow_mcp/config.py` | Pydantic settings from env, server modes |
| `src/roboflow_mcp/client.py` | Async httpx client: auth, retries, quotas, circuit breaker |
| `src/roboflow_mcp/guards.py` | Tool allow/deny lists, workspace allowlist, mode gates |
| `src/roboflow_mcp/safety/` | URL (SSRF), local-path, image and untrusted-text guards |
| `src/roboflow_mcp/audit.py` | JSONL audit log |
| `src/roboflow_mcp/errors.py` | Typed exceptions |
| `src/roboflow_mcp/logging.py` | Structured logging, secret scrubber |
| `src/roboflow_mcp/models/` | Pydantic request and response models |
| `src/roboflow_mcp/tools/` | One module per domain |
| `src/roboflow_mcp/resources/` | Read-only MCP resources |
| `tests/unit/` | Unit tests, HTTP mocked with `respx` |
| `tests/redteam/` | Adversarial inputs: SSRF, path traversal, prompt injection, malformed images |

## Testing layers

| Layer | What it covers | Runs in CI? |
|---|---|---|
| Unit | One tool or module at a time, HTTP mocked with `respx` | Yes |
| Red team | Adversarial input corpora against the safety guards | Yes |
| Container smoke | Builds the Docker image; the server must answer an MCP `initialize` | Yes |
| Contract | Real Roboflow API calls | Not yet: the `contract` pytest marker exists, no tests use it |
