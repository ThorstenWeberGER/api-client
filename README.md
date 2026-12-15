![api_client: rate limits, retries and pagination in one Python file. A diagram shows every call passing through _throttle(), session.request with retries on 429 and 5xx (backoff 0, 2, 4, 8 s), a JSON parse and a status check that returns a dict or list or raises APIError. Below it, the three paginate() modes, cursor, offset and page, with their stop rules](docs/hero-banner.png)

# api_client: generic REST API client

A minimal, self-contained HTTP client for REST APIs.

It is designed for a small data team that needs reliable API calls without the overhead of a heavy framework. One class, `APIClient`, throttles your requests, retries on 429 and 5xx, raises `APIError` with a remediation hint, and pages through results in cursor, offset or page mode. Load it as a module into your api_script.py, configure it with constructor kwargs, and go. See `main.py` as an example.

## Table of contents

- [Quick start](#quick-start)
- [Constructor arguments](#constructor-arguments)
- [Retry, backoff, and timeout](#retry-backoff-and-timeout)
- [Pagination strategies](#pagination-strategies)
- [GraphQL](#graphql)
- [HubSpot-style POST search pagination](#hubspot-style-post-search-pagination)
- [Error handling](#error-handling)
- [Logging](#logging)
- [Method reference](#method-reference)
- [Architecture overview](#architecture-overview)
- [Key design decisions](#key-design-decisions)
- [File structure](#file-structure)
- [Running tests](#running-tests)
- [Future improvements](#future-improvements)

## Quick start

Install the dependencies:

```bash
pip install -r requirements.txt
```

Then create a client and call the API:

```python
import os
from api_client import APIClient, APIError

client = APIClient(
    base_url = "https://api.example.com",
    api_key  = os.environ.get("API_KEY", ""),
)

# Single requests — convenience methods
user   = client.get("/users/42")
order  = client.post("/orders", data={"item": "widget", "qty": 3})
_      = client.put("/orders/7", data={"qty": 5})
_      = client.patch("/orders/7", data={"status": "shipped"})
_      = client.delete("/orders/99")

# Paginate — yields one page (list) at a time
for page in client.paginate("/orders", params={"status": "open"}):
    for order in page:
        print(order)

# Cap total rows fetched
for page in client.paginate("/events", max_rows=500):
    process(page)

# Error handling
try:
    client.get("/protected")
except APIError as e:
    print(e.status, e)   # 401  [GET /protected] HTTP 401 — Authentication credentials were missing ...
```

## Constructor arguments

You pass all configuration as keyword arguments to `APIClient()`. The client reads no files.

| Kwarg | Default | Description |
|---|---|---|
| `base_url` | *(required)* | Root URL of the API, e.g. `https://api.example.com` |
| `api_key` | `""` | Bearer token. Pass `""` for public APIs. |
| `api_key_env` | `"API_KEY"` | Env-var name shown in authentication error messages. The key itself is never logged. |
| `rate_delay` | `6.0` | Minimum seconds between requests. `6.0` → 10 req/min; `0.2` → 5 req/s. |
| `max_retries` | `4` | Retry attempts on 429 / 5xx before raising. Backoff: 0 s, 2 s, 4 s, 8 s. |
| `page_size` | `100` | Items per page for all pagination modes. |
| `timeout` | `30` | HTTP request timeout in seconds. |
| `pagination_mode` | `"cursor"` | Default pagination strategy: `"cursor"`, `"offset"`, or `"page"`. |
| `data_key` | `"data"` | Dict key holding the items list in paginated responses. Ignored when the API returns a bare JSON array. |
| `cursor_key` | `"next_cursor"` | Cursor mode: response key carrying the next-page token. Supports dot-notation (e.g. `"paging.next.after"`). |
| `cursor_param` | `"cursor"` | Cursor mode (GET): query-parameter name used to send the cursor on subsequent requests. Set to `"after"` for GitHub, `"page_token"` for Google, `"starting_after"` for Stripe. |
| `total_key` | `"total"` | Offset mode: response key carrying the total record count (enables early-stop). |
| `offset_param` | `"offset"` | Query-parameter name for the offset value (e.g. `"_start"` for JSONPlaceholder). |
| `limit_param` | `"limit"` | Query-parameter name for the page size, used by all three pagination modes. |
| `max_rows` | `None` | Cap total items returned across all pages. `None` fetches everything. Can be overridden per `paginate()` call. |
| `cursor_body_key` | `"after"` | Key in the POST body to carry the next-page cursor. Used by `search()` (POST-based pagination). |

## Retry, backoff, and timeout

You configure retries and timing entirely through the constructor:

```python
client = APIClient(
    base_url    = "https://api.example.com",
    api_key     = os.environ.get("API_KEY", ""),
    max_retries = 4,      # retry up to 4 times on 429 / 5xx
    timeout     = 30,     # seconds per request
    rate_delay  = 1.0,    # minimum gap between requests (1 req/s)
)
```

The backoff schedule is 0 s, 2 s, 4 s, 8 s, with `backoff_factor=1` fixed internally. The constructor cannot change it.

The client retries on status codes 429, 500, 502, 503 and 504. When the server sends a `Retry-After` header, urllib3 honours it automatically.

Once the client has used up `max_retries` attempts, it logs the failure at `ERROR` and raises an `APIError`.

## Pagination strategies

Choose the mode that matches your API. Set `pagination_mode` as the default in the constructor, or override it per call with the `mode=` argument.

### Cursor-based (`"cursor"`)

The API returns an opaque token with each response. The client passes it back as a `cursor` query parameter on the next request.

**Stop condition:** the response has no cursor token, or the items list is empty.

**Use when:** the API is HubSpot, Stripe, Twitter/X, Salesforce, or any modern service that uses page tokens instead of numeric offsets. This is the safest mode for large or frequently-changing datasets. It avoids the drift/skip problem that offset pagination has under concurrent writes.

```python
client = APIClient(
    base_url        = "https://api.example.com",
    api_key         = os.environ.get("API_KEY", ""),
    pagination_mode = "cursor",
    cursor_key      = "next_cursor",   # response key; dot paths like "paging.next.after" work
    cursor_param    = "cursor",        # or "after", "page_token", etc.
    limit_param     = "limit",
)

for page in client.paginate("/tickets", params={"status": "open"}):
    ...
```

### Offset/limit (`"offset"`)

The client tracks an integer offset and increments it by `page_size` after each request. If the API returns a `total` count, the client uses it to stop without a final empty request.

**Stop conditions:** empty response, partial last page (`len < page_size`), or `offset >= total` when the API provides a total.

**Use when:** the API is built on a SQL database and exposes `offset`/`limit` (or equivalent) params. This is common in Django REST Framework, FastAPI, and many internal data APIs.

```python
client = APIClient(
    base_url        = "https://api.example.com",
    pagination_mode = "offset",
    offset_param    = "_start",        # adjust to match your API
    limit_param     = "_limit",
    total_key       = "total",
)

for page in client.paginate("/reports"):
    ...
```

### Page number (`"page"`)

The client increments a `page` counter starting at 1 and sends it as a query parameter alongside the page size.

**Stop conditions:** empty response or partial last page.

**Use when:** the API uses a `page` + `limit` (or `per_page`) interface. This is common in GitHub, many older Rails/Django APIs, and any framework that exposes page-number controls to end users.

```python
client = APIClient(
    base_url        = "https://api.example.com",
    pagination_mode = "page",
    limit_param     = "per_page",     # or "limit", "page_size"
)

for page in client.paginate("/repos", params={"sort": "updated"}):
    ...
```

### Overriding mode and max_rows per call

You can override both for a single call:

```python
# Override mode for a single call
for page in client.paginate("/legacy", mode="page"):
    ...

# Cap rows for this call only (overrides the constructor default)
for page in client.paginate("/events", max_rows=500):
    ...
```

## GraphQL

GraphQL APIs use HTTP POST, so the client supports them without a special transport. Send queries with the `graphql()` helper:

```python
# One-off GraphQL query
result = client.graphql(
    "{ user(id: 1) { name email } }",
    path="/graphql",          # defaults to /graphql
)

# With variables
result = client.graphql(
    query     = "query GetUser($id: ID!) { user(id: $id) { name email } }",
    variables = {"id": "42"},
)
```

`graphql()` sends `POST /graphql` with body `{"query": "...", "variables": {...}}` and returns the parsed response.

Pagination over GraphQL is manual, because GraphQL schemas vary too widely to automate cursor extraction. Call `graphql()` in a loop and parse the cursor from the response yourself:

```python
cursor = None
while True:
    result = client.graphql(
        query     = "query ($after: String) { orders(first: 100, after: $after) { edges { node { id } } pageInfo { endCursor hasNextPage } } }",
        variables = {"after": cursor},
    )
    orders = result["data"]["orders"]
    process(orders["edges"])
    if not orders["pageInfo"]["hasNextPage"]:
        break
    cursor = orders["pageInfo"]["endCursor"]
```

## HubSpot-style POST search pagination

Some APIs, most notably HubSpot CRM search, use `POST` to fetch paginated data. They expect the cursor for the next page in the **POST body**, not as a query parameter.

For these, use the `search()` method. Two constructor params control its cursor:

- `cursor_body_key` (default `"after"`): the key in the POST body that carries the next-page cursor.
- `cursor_key`: supports **dot-notation paths** (e.g., `"paging.next.after"`) to reach nested cursor values in the response.

```python
client = APIClient(
    base_url         = "https://api.hubapi.com",
    api_key          = os.environ.get("HUBSPOT_API_KEY"),
    data_key         = "results",           # HubSpot wraps items in "results"
    cursor_key       = "paging.next.after", # dot-notation nested path
    cursor_body_key  = "after",             # sent in POST body for next page
    limit_param      = "limit",
)

for page in client.search(
    "/crm/v3/objects/contacts/search",
    body = {
        "filterGroups": [{"filters": [{"propertyName": "email", "operator": "CONTAINS_TOKEN", "value": "example.com"}]}],
        "properties": ["email", "firstname", "lastname"],
    },
    max_rows = 500,
):
    for contact in page:
        process(contact)
```

`search()` sends `POST` for every page. On each subsequent page it merges `{cursor_body_key: <cursor>}` into the POST body. It stops when the response has no cursor, the page is empty, or it reaches `max_rows`.

The internal `_deep_get(obj, key_path, default)` helper handles the dot-notation traversal. That is how `cursor_key = "paging.next.after"` extracts a deeply nested cursor value from the response dict.

## Error handling

Every failure raises `APIError`. Catch it by name, and never catch bare `Exception` in production pipelines.

```python
from api_client import APIClient, APIError

try:
    data = client.get("/protected-resource")
except APIError as e:
    print(e.status)   # HTTP status code (int), or None for network/parse failures
    print(e.body)     # parsed dict/list, raw bytes, or str error message
    print(e)          # human-readable message with remediation hint
```

### Error message reference

| Condition | `status` | Message includes |
|---|---|---|
| 400 | `400` | "The server rejected the request as malformed or missing required fields. Check the request body and parameters against the API documentation. Response: ..." |
| 401 | `401` | "Authentication credentials were missing or rejected by the server. Pass a valid API key via the 'api_key' argument (env var '...')." |
| 403 | `403` | "Access to this resource was denied despite valid credentials. Your account lacks the required permission; check the API's access-control settings or contact the API owner." |
| 404 | `404` | "The requested resource does not exist at this path. Verify the path and resource ID are correct and the resource has not been deleted." |
| 422 | `422` | "The request was understood but the data failed validation. Review the field requirements and constraints for this endpoint. Response: ..." |
| 429 | `429` | "The API rejected this request because the rate limit was reached. Increase 'rate_delay' to add more spacing between requests, or reduce concurrency." |
| 500 | `500` | "The server encountered an internal error processing the request. This is a bug on the API's side; report it to the maintainer or check their status page." |
| 502, 503, 504 | `502` / `503` / `504` | "The API gateway or upstream service is temporarily unavailable. Wait a few minutes and retry, or check the API status page." |
| Other 4xx | `4xx` | "Client error: the server could not process this request. Check the request parameters and body. Response: ..." |
| Other 5xx | `5xx` | "The server returned an unexpected error. Retry later or check the API status page." |
| Non-JSON body on 2xx | `2xx` | "Response is not valid JSON. Got: ..." + byte preview |
| Network error (ConnectionError, Timeout, max retries exhausted) | `None` | "Request failed — ConnectionError: ..." |

The client retries 429, 500, 502, 503 and 504 first. When those retries run out, `status` holds the last HTTP status and the message ends with "(failed after N retries)".

## Logging

The client logs through Python's standard `logging` module. The module logger name is `api_client`. The library configures no handlers; that is always left to the caller, and Python's `logging` module shows no output until a handler exists.

`main.py` calls `logging.basicConfig(level=logging.INFO, ...)`, which writes to stderr. In Lambda or other production environments you configure the handler differently (CloudWatch, structured JSON, a file). The messages the client emits stay the same regardless.

### Activating logging

```python
import logging

# Development — see everything
logging.basicConfig(level=logging.DEBUG, format="%(asctime)s %(levelname)s %(message)s")

# Production — request audit trail + pagination summaries + all errors
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
```

To target the client's logger without affecting the rest of your application:

```python
logging.getLogger("api_client").setLevel(logging.DEBUG)
```

### Log level reference

This table is a reference guide. It does nothing on its own.

| Level | Where | What you see |
|---|---|---|
| `DEBUG` | `__init__` | Client config on startup: base URL, rate delay, retries, pagination mode |
| `DEBUG` | `__init__` | `"APIClient ready: https://…"` after successful initialisation |
| `DEBUG` | `_throttle` | `"Rate-limiting: sleeping 0.340s"`, only when a sleep actually happens |
| `DEBUG` | `request` | Full request URL before the request is sent |
| `DEBUG` | `request` | `"JSON parse failed — …"` when a response body is not valid JSON |
| `DEBUG` | `request` | Response byte size on success |
| `DEBUG` | `request` | `"empty/no-content response"` on HTTP 204 |
| `DEBUG` | pagination | `"Starting pagination: path=… mode=… page_size=… max_rows=…"` |
| `DEBUG` | pagination | `"Fetching page N"` with offset/cursor/page details |
| `DEBUG` | pagination | `"Page N → X items"` after each successful page |
| `DEBUG` | pagination | Stop-reason message: empty response / no cursor / partial page / total reached |
| `INFO` | `request` | `"GET /orders → HTTP 200"`: one line per HTTP request/response |
| `INFO` | `_LoggingRetry` | `"Rate-limited (HTTP 429): … — 3 attempt(s) remaining"` |
| `INFO` | pagination | `"max_rows (N) reached after page P — stopping"` |
| `INFO` | pagination | `"Offset pagination complete: /orders — 5 pages, 487 rows total"` |
| `ERROR` | `request` | Full actionable message before every `APIError` is raised |
| `ERROR` | `request` | `"[GET /orders] Request failed — ConnectionError: …"` on network failure |
| `ERROR` | `_LoggingRetry` | `"Max retries exhausted: GET … — last status HTTP 500"` |

### The `_LoggingRetry` class

urllib3's built-in `Retry` handles the mechanics of retrying but gives no visibility into what it does. `_LoggingRetry` is a thin subclass that overrides `increment()`, the single method urllib3 calls before every retry attempt. It emits structured log messages:

- **HTTP 429** → `log.info`: operators see rate-limiting at `INFO` without enabling `DEBUG`.
- **Other retried errors (5xx, connection errors)** → `log.debug`: keeps `INFO` output clean during transient blips.
- **Retries exhausted** → `log.error` before re-raising: the failure is always visible, whatever the caller's log level.

`_LoggingRetry` is an internal implementation detail. Callers never interact with it directly.

### Sample output

At `INFO` level (production style) you get one line per request, plus summaries:

```
2024-01-15 10:23:01 INFO GET /orders → HTTP 200
2024-01-15 10:23:02 INFO GET /orders → HTTP 200
2024-01-15 10:23:02 INFO GET /orders → HTTP 429
2024-01-15 10:23:02 INFO Rate-limited (HTTP 429): GET https://api.example.com/orders — waiting before retry (3 attempt(s) remaining)
2024-01-15 10:23:05 INFO GET /orders → HTTP 200
2024-01-15 10:23:06 INFO GET /orders → HTTP 200
2024-01-15 10:23:06 INFO Offset pagination complete: /orders — 5 pages, 487 rows total
```

At `DEBUG` level (development and troubleshooting) you get a full trace:

```
2024-01-15 10:23:01 DEBUG Setting up APIClient: base_url=https://api.example.com  rate_delay=0.2s  max_retries=4  pagination=offset
2024-01-15 10:23:01 DEBUG APIClient ready: https://api.example.com
2024-01-15 10:23:01 DEBUG Starting pagination: path=/orders  mode=offset  page_size=100  max_rows=None
2024-01-15 10:23:01 DEBUG Offset: fetching page 1 (offset=0, limit=100) from /orders
2024-01-15 10:23:01 DEBUG → GET https://api.example.com/orders?limit=100&offset=0
2024-01-15 10:23:01 INFO  GET /orders → HTTP 200
2024-01-15 10:23:01 DEBUG Offset: page 1 → 100 items
2024-01-15 10:23:01 DEBUG Rate-limiting: sleeping 0.180s
...
2024-01-15 10:23:06 DEBUG Offset: partial page (87 < 100) on page 5 — done
2024-01-15 10:23:06 INFO  Offset pagination complete: /orders — 5 pages, 487 rows total
```

An error case is visible at any log level:

```
2024-01-15 10:23:01 INFO  GET /orders → HTTP 401
2024-01-15 10:23:01 ERROR [GET /orders] HTTP 401 — Authentication credentials were missing or rejected by the server. Pass a valid API key via the 'api_key' argument (env var 'API_KEY').
```

## Method reference

### Public methods

| Method | Purpose |
|---|---|
| `request(method, path, data, params)` | Low-level: send any HTTP request, return parsed JSON |
| `get(path, params)` | Shorthand for GET requests |
| `post(path, data, params)` | Shorthand for POST requests |
| `put(path, data, params)` | Shorthand for PUT requests |
| `patch(path, data, params)` | Shorthand for PATCH requests |
| `delete(path, data, params)` | Shorthand for DELETE requests |
| `graphql(query, variables, path)` | Execute a GraphQL query via POST |
| `paginate(path, params, page_size, mode, max_rows)` | Generator that yields pages; supports cursor, offset, and page modes |
| `search(path, body, page_size, max_rows)` | POST-based cursor pagination (HubSpot-style) |

### Private methods

| Method | Purpose |
|---|---|
| `_build_session(api_key, max_retries)` | Create `requests.Session` with retry adapter |
| `_throttle()` | Enforce minimum inter-request delay |
| `_http_error_msg(method, path, status, body)` | Build actionable error message with remediation hint |
| `_items(res)` | Extract items list from response (bare array or dict wrapper) |
| `_deep_get(obj, key_path, default)` | Traverse a nested dict using a dot-notation key path |
| `_truncate_to_limit(items, total_rows, max_rows)` | Apply per-call row cap; returns `(items, stop_flag)` |
| `_paginate_cursor(path, params, page_size, max_rows)` | Cursor-based pagination implementation |
| `_paginate_offset(path, params, page_size, max_rows)` | Offset-based pagination implementation |
| `_paginate_pages(path, params, page_size, max_rows)` | Page-number pagination implementation |
| `_paginate_search(path, body, page_size, max_rows)` | POST cursor pagination implementation (used by `search()`) |

## Architecture overview

The diagram shows how the caller, the three layers inside `APIClient`, the shared page helpers and the two external libraries connect.

```mermaid
flowchart TD
    classDef extNode    fill:#E8EAED,stroke:#9AA0A6,color:#3C4043
    classDef retryNode  fill:#E8F0FE,stroke:#4285F4,color:#174EA6,font-weight:bold
    classDef errNode    fill:#FCE8E6,stroke:#EA4335,color:#C5221F,font-weight:bold
    classDef initNode   fill:#E6F4EA,stroke:#34A853,color:#137333
    classDef reqNode    fill:#FFF8E1,stroke:#F9AB00,color:#7A5800
    classDef callNode   fill:#FEEFC3,stroke:#F29900,color:#7A5800,font-weight:bold,stroke-width:2px
    classDef pagEntry   fill:#EDD9FB,stroke:#9334E6,color:#4A0072,font-weight:bold,stroke-width:2px
    classDef pagNode    fill:#F3E8FD,stroke:#9334E6,color:#6200EE
    classDef helpNode   fill:#E6F4F0,stroke:#137333,color:#0D6E4A
    classDef callerNode fill:#FEF3E2,stroke:#FA7B17,color:#B45309,font-weight:bold

    subgraph ext["External Libraries"]
        U["urllib3.Retry\nbase retry class from urllib3"]
        S["requests.Session\npersistent HTTP session"]
    end

    subgraph lib["api_client.py"]
        LR["_LoggingRetry\n---\nextends urllib3.Retry\noverrides increment() before every retry\nHTTP 429 → log.INFO\nHTTP 5xx or connection → log.DEBUG\nretries exhausted → log.ERROR then re-raise"]

        AE["APIError\n---\nextends Exception\nstatus: int or None (None = network failure)\nbody: parsed dict, raw bytes, or error string\nalways logged at ERROR before raising"]

        subgraph AC["APIClient"]

            subgraph IG["Initialization"]
                BUILD["_build_session()\nCreates requests.Session\nMounts HTTPAdapter with _LoggingRetry\nSets Authorization Bearer once on session"]
            end

            subgraph RG["Request Layer"]
                THROTTLE["_throttle()\ngap = rate_delay - elapsed since last call\nSleeps only the remaining gap\nFirst call never sleeps (_last_call starts at 0.0)"]
                ERRMSG["_http_error_msg()\n401 → pass a valid API key hint\n403 → missing permission hint\n404 → verify path hint\n429 → increase rate_delay hint\n5xx → status page hint\n400, 422, other 4xx → adds the response body"]
                CALL["request(method, path, data, params)\n1. _throttle()\n2. session.request() retried by _LoggingRetry\n3. parse JSON best-effort\n4. non-2xx → _http_error_msg() → raise APIError\nReturns dict or list on success"]
            end

            subgraph PG["Pagination Layer"]
                PAG["paginate(path, mode, max_rows)\nPublic entry point, yields one page at a time\nResolves mode and max_rows per call\nRaises ValueError for unknown mode"]
                PC["_paginate_cursor()\nSends cursor= param each request\nStops: no cursor, empty items, max_rows hit"]
                PO["_paginate_offset()\nIncrements offset by page_size each request\nStops: empty, partial page, offset >= total, max_rows hit"]
                PP["_paginate_pages()\nSends page = 1, 2, 3 and increments\nStops: empty, partial page, max_rows hit"]
            end

            subgraph HG["Page Helpers — used by all three paginators on every page"]
                HELPERS["_items(res)\nExtracts items list from any response shape.\nBare JSON array → returned directly.\nDict → returns res.get(data_key) or empty list.\n- - - - - - - - - - - - - - - -\n_truncate_to_limit(items, total_rows, max_rows)\nremaining = max_rows - total_rows_so_far\nlen >= remaining: return truncated list, True\nlen < remaining: return items, False\nTrue = stop signal. Shared by all three paginators."]
            end

        end
    end

    CALLER["Caller: your script\nAPIClient(base_url=..., api_key=..., ...)\nclient.get() / client.post() / client.request()\nclient.paginate() / client.graphql() / client.search()\ntry/except APIError"]

    U -->|extends| LR
    LR -->|used in| BUILD
    BUILD -->|creates self.session| S
    S -->|self.session.request| CALL

    CALLER -->|creates| AC
    CALLER -->|calls| CALL
    CALLER -->|calls| PAG
    CALLER -->|catches| AE

    CALL -->|step 1| THROTTLE
    CALL -->|on HTTP error| ERRMSG
    ERRMSG -->|raises| AE
    CALL -->|on network or parse error| AE

    PAG -->|mode=cursor| PC
    PAG -->|mode=offset| PO
    PAG -->|mode=page| PP
    PC & PO & PP -->|each page| CALL
    PC & PO & PP -->|uses| HELPERS

    class U extNode
    class S extNode
    class LR retryNode
    class AE errNode
    class BUILD initNode
    class THROTTLE reqNode
    class ERRMSG reqNode
    class CALL callNode
    class PAG pagEntry
    class PC pagNode
    class PO pagNode
    class PP pagNode
    class HELPERS helpNode
    class CALLER callerNode

    style ext fill:#F8F9FA,stroke:#9AA0A6
    style lib fill:#F0F4FD,stroke:#1A73E8
    style AC  fill:#E8EDF9,stroke:#1A73E8,stroke-width:2px
    style IG  fill:#E6F4EA,stroke:#34A853
    style RG  fill:#FFFDE7,stroke:#F9AB00
    style PG  fill:#F3E8FD,stroke:#9334E6
    style HG  fill:#E6F4F0,stroke:#137333
```

## Key design decisions

### Why requests?

`requests` wraps urllib3 with a cleaner interface. `session.request()` handles URL encoding, JSON body serialisation, and auth headers automatically, which removes ~20 lines of manual plumbing from `request()`. Because `requests` uses urllib3 internally, `HTTPAdapter(max_retries=_LoggingRetry(...))` works without modification, so the retry logging hook survived the switch unchanged. The client sets auth headers once on the `Session` instead of rebuilding them per request.

### Why explicit constructor kwargs?

Passing values as visible arguments in code, instead of loading a separate config file, gives you two things:

- IDE completion and type hints: editors show every option and its default.
- Config next to the call site: the `APIClient(...)` block in `main.py` is the single source of truth, with no parallel YAML file to keep in sync.

### Why three pagination modes in one class?

Different APIs in the data ecosystem use different conventions. Cursor mode covers modern APIs (HubSpot, Stripe); offset/limit covers SQL-backed services; page numbers cover GitHub and older frameworks. A single `paginate()` entry point with a `mode` parameter keeps the caller interface simple: one method to learn, three behaviours via config.

### Why parse JSON before checking the HTTP status?

Some APIs return meaningful JSON error bodies on 4xx responses (validation errors, rate-limit details). Others return plain text. Parsing best-effort first means callers always get the richest available information. The HTTP status message always takes priority, so an error is never misclassified as a parse failure.

### Why `_LoggingRetry` instead of wrapping `request()`?

Retry logic lives inside urllib3's connection pool. By the time `request()` sees a response, urllib3 has already retried transient errors silently. A try/except around `request()` only catches failures after all retries are exhausted. Subclassing `Retry.increment()` is the only reliable hook that fires on every attempt, including the ones that succeed on a later try.

### Why `log.error` before raising, not just raising?

Raising `APIError` passes the error to the caller, but not every caller logs it; some catch it and continue. `log.error` puts the failure in the log stream immediately, whatever the caller does with the exception. This matters in pipelines, where a caught error might be skipped silently but still needs to be auditable.

## File structure

```
api-client/
├── api_client.py                # APIClient class and APIError exception: import this
├── main.py                      # Entry point: configures client, runs a demo against jsonplaceholder
├── requirements.txt             # requests, responses, pytest, tenacity, dotenv
├── test_api_client.py           # 69 unit tests in 10 test classes
├── test_error_responses.py      # 25 tests of the error message for each HTTP error class
├── test_responses.py            # demo of the responses library, written for pytest
├── test_magic_mock.py           # short MagicMock demo script, no tests
├── retry_examples.py            # retry examples with the tenacity library
├── responses_cheatsheet.md      # cheat sheet for the responses library
├── technical_info_test_mock.md  # notes on using MagicMock in API unit tests
├── docs/                        # hero banner (HTML, PNG) and render_banner.py
├── CLAUDE.md                    # codebase guide for AI assistants
└── README.md
```

## Running tests

```bash
python -m unittest test_api_client.py -v
python -m unittest test_error_responses.py -v
```

These two files use only the standard library (`unittest`, `unittest.mock`) and make no network calls. `test_responses.py` is different: it is a short demo of the third-party `responses` library, written for pytest.

The 10 test classes in `test_api_client.py` cover:

| Class | What is tested |
|---|---|
| `TestRateLimiting` | First call does not sleep; subsequent calls sleep only the remaining gap |
| `TestHttpMethods` | `get()`, `post()`, `put()`, `patch()`, `delete()` and `request()` send the right HTTP method; params and the JSON body are passed through |
| `TestUrlEncoding` | Params dict is passed intact to requests (spaces, ampersands, multiple keys) |
| `TestHttpErrors` | 401, 403, 404, 422, 500 each raise `APIError` with the right message; network errors raise `APIError` with `status=None` |
| `TestPagination` | All three modes stop correctly; cursor token forwarded on second call |
| `TestJsonParseFailure` | Non-JSON and invalid UTF-8 bodies raise `APIError` with a preview |
| `TestMaxRows` | `max_rows` cap stops pagination early and truncates the final page correctly |
| `TestGraphQL` | `graphql()` posts to `/graphql` or a custom path, sends the query and variables, returns the parsed response and logs a warning when the response has `errors` |
| `TestSearchPagination` | `search()` sends POST with the body and `limit` as JSON, follows a nested cursor, sends the cursor in the body of the next request, and stops on empty results or at `max_rows` |
| `TestDeepGet` | `_deep_get()` reads flat and dot-notation keys, returns the default for missing keys or non-dict input, and returns falsy values such as `0` |

## Future improvements

### Add API key rotation

Store multiple keys as a list, and round-robin or retry with the next key on 429. Implement it as a method on `APIClient` that replaces `self.api_key` and rebuilds `self.session` via `_build_session`.

### Redirect logs to a file or structured sink

```python
handler = logging.FileHandler("api_client.log")
handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logging.getLogger("api_client").addHandler(handler)
```

For JSON-structured logs (e.g. for Datadog or CloudWatch), swap the formatter for a JSON formatter such as `python-json-logger`.

### Switch to OAuth 2.0 / token refresh

Subclass `APIClient` and override `request()` to catch `APIError` with `status == 401`. Then refresh the token, update `self.api_key`, rebuild `self.session`, and retry once. The base `request()` stays unchanged.

### Replace requests with httpx for async support

Swap `requests.Session.request()` for `httpx.AsyncClient.request()` and make `request()` and `paginate()` async. The rate limiter becomes `asyncio.sleep(gap)`, and `_LoggingRetry` becomes an httpx event hook. The public interface does not change.
