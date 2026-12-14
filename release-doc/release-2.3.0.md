# Release 2.3.0 — API Access Token for Selected Routes, Safe URL Fetching, Acronym Status and Source

## Table of Contents

- [Release 2.3.0 — API Access Token for Selected Routes, Safe URL Fetching, Acronym Status and Source](#release-230--api-access-token-for-selected-routes-safe-url-fetching-acronym-status-and-source)
  - [Table of Contents](#table-of-contents)
  - [What's New](#whats-new)
  - [New Configuration](#new-configuration)
  - [Dependencies](#dependencies)
  - [Deployment](#deployment)
  - [Known limits](#known-limits)
  - [Rollback](#rollback)

---

## What's New

**API access**

- **Token check for selected routes.** With `INTERNAL_TOKEN_ENFORCED=true`, these routes need the `internal_access_token` header (same value as `INTERNAL_API_TOKEN`); a missing or wrong token gets `401`:
  - `POST /api/documents` (upload), `PUT /api/documents/{source_id}` (replace), `PUT /api/documents/{source_id}/upsert`
  - `PATCH /api/documents/{source_id}/metadata`, `PATCH /api/documents/{source_id}/theme`
  - `DELETE /api/documents/{source_id}`, `DELETE /api/cache/redis`
  - `GET /api/acronyms`, `POST /api/acronyms/bulkUpload`, `PATCH /api/acronyms/{acronym}/status`
- **Open routes.** Search and read routes stay open: `/api/documents/search`, `/api/documents/text-search`, `/api/documents/check-similarity`, `/api/documents/verify-sources`, `/api/query/` and `/api/health`.
- The check is set on each protected route (`dependencies=[Depends(verify_internal_token_if_enforced)]`); a new route that needs protection must add it too.
- **Off by default.** With `INTERNAL_TOKEN_ENFORCED=false` (the default), every route is open, so current callers keep working until they send the header.
- **Change from 2.2.0:** the acronym endpoints always needed the token in 2.2.0. They now need it only when `INTERNAL_TOKEN_ENFORCED=true`, so with the default they are open, including `POST /api/acronyms/bulkUpload`.
- **Allowed frontend origins (CORS).** `ALLOWED_HOST` lists the frontend origins whose browser pages may call the API, the same setting as in the other ELEVATE services. The default `*` allows every origin. In 2.2.0 the service sent no CORS headers, so browsers blocked every origin. This only affects browsers: server-to-server calls, Postman and curl are not checked; the token above protects those.

**URL fetching (`metadata.markdown_url`)**

When an upload, replace or upsert sends `metadata.markdown_url`, the service fetches that URL and embeds its text. These checks stop the URL from being used to read internal systems:

- **Allowed hosts.** The URL's host must be in `MARKDOWN_URL_ALLOWED_HOSTS`, or the request gets `400` before anything is fetched. The host is read with `urlparse`, so `http://allowed.org@169.254.169.254/` is checked as `169.254.169.254`. The default `*` allows every host, so behaviour is the same as 2.2.0 until the list is set.
- **No redirects.** The service no longer follows redirects. A redirect answer gets `400` with the target address, so the caller can send the final URL. Before, an allowed host could redirect the service to an internal address.
- **Size limit.** The page is read in parts and stops with `413` once it passes `MAX_FILE_SIZE_MB` (the same limit as file uploads).
- `http://` and `https://` URLs are both still accepted; other schemes get `400` as before.

**Acronym registry (first part of the LLM fallback)**

- **`status` and `source` columns replace `is_active`** in `acronym_mapping` (migration `977c1515a8e6`):
  - `status`: `active`, `pending` (found by the LLM, not reviewed), `inactive` or `rejected`.
  - `source`: `user` (bulk upload or seed CSV) or `llm`.
  - Existing rows: `is_active=true` becomes `active`, `false` becomes `inactive`; all get `source=user`.
- **Search reads `active` and `pending` rows** (Redis and Postgres); `inactive` and `rejected` rows are never used.
- **Bulk upload is unchanged for callers.** The CSV keeps its `is_active` column: `true` saves `status=active, source=user` (this also takes over a row the LLM found), `false` saves `status=inactive`.
- **`GET /api/acronyms`:** `status` replaces `is_active`. Each item drops `is_active` and adds `status` and `source`. The `is_active` filter is removed. New `status` filter (`active`, `pending`, `inactive` or `rejected`); `status=pending` lists the acronyms waiting for review.
- **Admin review endpoint `PATCH /api/acronyms/{acronym}/status`**, body `{"status": "<new status>"}` (same token check as the other acronym routes; `400` for an unknown status, `409` for a change that is not allowed, `404` for an unknown acronym):
  - `pending` -> `active` (approve) or `rejected` (the LLM was wrong).
  - `active` -> `inactive` (soft delete, the row stays).
  - `inactive` or `rejected` -> `active` (turn back on).
  - It deletes the acronym's Redis key after the change, so search uses the new status at once; the response has `previous_status`, `cache_refreshed` and the row.
- **Acronym candidate detection** (`app/services/acronym_candidates.py`): finds the words of a query that may be acronyms missing from the registry.
- **AI service call** (`app/services/acronym_llm.py`), only with `ACRONYM_LLM_ENABLED=true`: search sends the candidates to the AI service and writes out the acronyms it finds in the same search. Found acronyms are saved as `status=pending, source=llm` rows, so later searches find them in the registry without the AI service; existing rows are never changed. Words the AI service says are not acronyms, and acronyms an admin turned off, are not sent to it again for `ACRONYM_LLM_NEGATIVE_CACHE_TTL` (Redis keys `acronym_llm_negative:<WORD>`). Any AI service failure only logs a warning; search goes on as before. With the flag off (the default), search results do not change.

---

## New Configuration

| Variable | Default | Description |
|---|---|---|
| `INTERNAL_TOKEN_ENFORCED` | `false` | `true`: the document write routes, cache clear and the acronym endpoints need the `internal_access_token` header; search routes stay open. Keep `false` until every caller sends the header on write calls. |
| `ACRONYM_CANDIDATE_ZIPF_THRESHOLD` | `4.0` | LLM fallback: words with a Zipf score at or above this are common English words and never acronym candidates. Lower = fewer words sent to the LLM. Must be above 0. |
| `ACRONYM_LLM_ENABLED` | `false` | LLM fallback: ask the AI service about acronym candidates during search. Needs `CACHE_ENABLED=true`; the service does not start otherwise. |
| `ACRONYM_LLM_TIMEOUT_SECONDS` | `5` | Longest time a search waits for the AI service. Must be above 0. |
| `ACRONYM_LLM_MAX_EXPANSIONS` | `3` | Most full forms kept per acronym from one LLM answer. Must be 1 or more. |
| `ACRONYM_LLM_TEMPERATURE` | empty | Temperature sent to the AI service, 0 to 2. Empty: not sent, so the model uses its own default. Keep empty for Claude Haiku 5.5 and newer: they reject any request that has temperature, so every LLM call fails. Set `0` for the most repeatable answers on models that accept it. |
| `ACRONYM_LLM_NEGATIVE_CACHE_TTL` | `604800` | Seconds (7 days) a word the AI service called "not an acronym" is not sent to it again. Must be above 0. |
| `ACRONYM_LLM_MAX_CALLS_PER_MINUTE` | `30` | Most AI service calls per minute, all workers and pods together (counted in Redis). Over it, or if Redis fails, search goes on without the LLM. Must be 1 or more. |
| `AI_SERVICE_BASE_URL`, `AI_SERVICE_TOKEN`, `AI_SERVICE_TENANT_ID`, `AI_SERVICE_PROVIDER`, `AI_SERVICE_MODEL` | — | AI service gateway (the one commons uses). Required when `ACRONYM_LLM_ENABLED=true`; the service does not start if one is empty. |
| `MARKDOWN_URL_ALLOWED_HOSTS` | `*` | Hosts `metadata.markdown_url` may point to, comma-separated, exact match (any case). Host only: no scheme, port or path. `*` allows every host. Empty allows no host, so every URL upload gets `400`. Example: `static.example.org`. |
| `ALLOWED_HOST` | `*` | Frontend origins whose browser pages may call the API (CORS), comma-separated. Full origin: scheme and host, plus the port if not the default; no path. `*` allows every origin. Empty allows no origin, as in 2.2.0. Example: `https://app.example.org`. |

`INTERNAL_API_TOKEN` (from 2.2.0) is the token value for this check. It is still required: the service does not start without it.

### Environment setup: copy-paste blocks

The two blocks below hold the same keys and values. Use the JSON block for Vault and the `KEY=value` block for a local `.env`. Neither block has comments, so it can be pasted as it is. Replace every `<...>` value first.

> **Note: values to update for each environment (QA, prod)**
>
> | Key | What to put | Needed when |
> |---|---|---|
> | `AI_SERVICE_BASE_URL`, `AI_SERVICE_TOKEN`, `AI_SERVICE_TENANT_ID`, `AI_SERVICE_PROVIDER`, `AI_SERVICE_MODEL` | The same AI service gateway values commons uses in that environment. | Only when `ACRONYM_LLM_ENABLED=true` |
> | `MARKDOWN_URL_ALLOWED_HOSTS` | Optional. The host the markdown files are served from, for example `static.example.org`. `*` allows any host. | Only to restrict URL uploads |
> | `ALLOWED_HOST` | Optional. The frontend origin, for example `https://app.example.org`. `*` allows any origin. | Only to restrict browser (CORS) calls |
>
> - `INTERNAL_TOKEN_ENFORCED`: keep `false` at first; set `true` after every caller sends the header (Deployment step 3).
> - `ACRONYM_LLM_ENABLED=true` also needs `CACHE_ENABLED=true`; the service does not start otherwise.
> - All other keys can keep the values shown.

**Vault (JSON):**

```json
{
  "INTERNAL_TOKEN_ENFORCED": "false",
  "MARKDOWN_URL_ALLOWED_HOSTS": "*",
  "ALLOWED_HOST": "*",
  "ACRONYM_LLM_ENABLED": "false",
  "ACRONYM_CANDIDATE_ZIPF_THRESHOLD": "4.0",
  "ACRONYM_LLM_TIMEOUT_SECONDS": "5",
  "ACRONYM_LLM_MAX_EXPANSIONS": "3",
  "ACRONYM_LLM_TEMPERATURE": "",
  "ACRONYM_LLM_NEGATIVE_CACHE_TTL": "604800",
  "ACRONYM_LLM_MAX_CALLS_PER_MINUTE": "30",
  "AI_SERVICE_BASE_URL": "<AI_SERVICE_BASE_URL>",
  "AI_SERVICE_TOKEN": "<AI_SERVICE_TOKEN>",
  "AI_SERVICE_TENANT_ID": "<AI_SERVICE_TENANT_ID>",
  "AI_SERVICE_PROVIDER": "<AI_SERVICE_PROVIDER>",
  "AI_SERVICE_MODEL": "<AI_SERVICE_MODEL>"
}
```

**`.env` (KEY=value):**

```dotenv
INTERNAL_TOKEN_ENFORCED=false
MARKDOWN_URL_ALLOWED_HOSTS=*
ALLOWED_HOST=*
ACRONYM_LLM_ENABLED=false
ACRONYM_CANDIDATE_ZIPF_THRESHOLD=4.0
ACRONYM_LLM_TIMEOUT_SECONDS=5
ACRONYM_LLM_MAX_EXPANSIONS=3
ACRONYM_LLM_TEMPERATURE=
ACRONYM_LLM_NEGATIVE_CACHE_TTL=604800
ACRONYM_LLM_MAX_CALLS_PER_MINUTE=30
AI_SERVICE_BASE_URL=<AI_SERVICE_BASE_URL>
AI_SERVICE_TOKEN=<AI_SERVICE_TOKEN>
AI_SERVICE_TENANT_ID=<AI_SERVICE_TENANT_ID>
AI_SERVICE_PROVIDER=<AI_SERVICE_PROVIDER>
AI_SERVICE_MODEL=<AI_SERVICE_MODEL>
```

---

## Dependencies

| Package | Version | Why |
|---|---|---|
| `wordfreq` | `>=3.1` | Zipf word frequency for acronym candidate detection |

---

## Deployment

1. Install the dependencies, run the migration, and deploy the code with the flag off (the default):
   ```bash
   pip install -r requirements.txt
   alembic upgrade head
   ```
   ```dotenv
   INTERNAL_TOKEN_ENFORCED=false
   ```
   Restart the service. Behaviour is the same as 2.2.0. Check the migration:
   ```sql
   SELECT status, source, COUNT(*) FROM acronym_mapping GROUP BY status, source;
   -- expect only active/user and inactive/user rows
   ```

2. Change every caller to send the header on each write call (upload, update, upsert, metadata, theme, delete, cache clear):
   ```
   internal_access_token: <INTERNAL_API_TOKEN>
   ```

3. Turn the check on and restart the service:
   ```dotenv
   INTERNAL_TOKEN_ENFORCED=true
   ```

4. **Smoke test** (the delete uses an id that does not exist, so no data changes):
   ```bash
   # Write route, no token -> expect 401
   curl -s -o /dev/null -w "%{http_code}\n" -X DELETE "http://<HOST>:<PORT>/api/documents/smoke-test-no-such-id"

   # Write route, with token -> expect 404 (passes the token check; the id does not exist)
   curl -s -o /dev/null -w "%{http_code}\n" -X DELETE "http://<HOST>:<PORT>/api/documents/smoke-test-no-such-id" \
     -H "internal_access_token: <INTERNAL_API_TOKEN>"

   # Search, no token -> expect 200
   curl -s -o /dev/null -w "%{http_code}\n" -X POST "http://<HOST>:<PORT>/api/documents/search" \
     -H 'Content-Type: application/json' -d '{"query":"test","top_k":1}'
   ```
   Also run one upload from each caller and confirm it is indexed (not `401`).

5. **URL hosts.** With the default `MARKDOWN_URL_ALLOWED_HOSTS=*`, no `.env` change is needed. To restrict URLs, set the host the callers' markdown files are served from and restart the service:
   ```dotenv
   MARKDOWN_URL_ALLOWED_HOSTS=static.example.org
   ```
   Smoke test (with the list set):
   ```bash
   # Host not in the list -> expect 400 "metadata.markdown_url host 'localhost' is not allowed ..."
   curl -s -w " HTTP %{http_code}\n" -X POST "http://<HOST>:<PORT>/api/documents" \
     -H "internal_access_token: <INTERNAL_API_TOKEN>" \
     -F "file=@any.txt" -F "source_id=url-check-1" -F "priority=P1" \
     -F 'metadata={"markdown_url":"http://localhost:6333/collections"}'
   ```
   Then upload one document from each caller with a `markdown_url` on the allowed host and confirm it is indexed. A caller that uploads in a background job can show "uploaded" even when this service refused the document, so check the document itself (for example with `/api/documents/verify-sources`), not only the caller's message.

6. **Frontend origins (CORS).** With the default `ALLOWED_HOST=*`, no `.env` change is needed. To allow only your frontend, set its origin and restart the service:
   ```dotenv
   ALLOWED_HOST=https://app.example.org
   ```
   Smoke test (with the origin set):
   ```bash
   # Listed origin -> expect "access-control-allow-origin: https://app.example.org"
   curl -s -o /dev/null -D - -X OPTIONS "http://<HOST>:<PORT>/api/documents/search" \
     -H "Origin: https://app.example.org" -H "Access-Control-Request-Method: POST" | grep -i access-control-allow-origin

   # Other origin -> expect HTTP 400 "Disallowed CORS origin"
   curl -s -w " HTTP %{http_code}\n" -X OPTIONS "http://<HOST>:<PORT>/api/documents/search" \
     -H "Origin: https://other.example.org" -H "Access-Control-Request-Method: POST"
   ```

---

## Known limits

- **URL host names are not resolved to IP addresses.** With `*`, or with a listed host whose DNS points to an internal IP, the service still fetches that address. A check that refuses private, loopback and link-local IPs (including `169.254.169.254`) after the DNS lookup is not part of this release.
- `http://` URLs are allowed, so their content can be read or changed on the way.
- **A wrong host list fails quietly for background callers.** If `MARKDOWN_URL_ALLOWED_HOSTS` leaves out the host a caller's markdown files are served from, every upload with a `markdown_url` from that caller gets `400` and is not indexed. A caller that uploads in a background job may still show the upload as successful.
- **`ALLOWED_HOST` does not control who can call the API.** Only browsers follow CORS, and even then the request still reaches the service; the browser only hides the answer from a page on another origin. The open routes (search and read) can still be called from Postman, curl or any server.
- **With `ACRONYM_LLM_ENABLED=true`, open search can add acronyms that all users get.** An acronym the AI service finds is saved as `pending` and used by every later search before an admin reviews it. A query written to trick the model could save a wrong full form for a word. The prompt treats the query as untrusted data, but this is not a guarantee; review `GET /api/acronyms?status=pending` and reject wrong rows with `PATCH /api/acronyms/{acronym}/status`.
- **The AI service call limit is for the whole service, not per caller.** Each search with new unknown words makes one AI service call, at most `ACRONYM_LLM_MAX_CALLS_PER_MINUTE` a minute. A caller that sends new words every time can use up a minute's calls; new words from other users are then not sent to the AI service until the next minute (their search still works, without the LLM). Per-caller rate limiting is planned for a later release.

---

## Rollback

**Token check — flag off:** set `INTERNAL_TOKEN_ENFORCED=false` and restart. Routes behave as in 2.2.0.

**URL hosts:** set `MARKDOWN_URL_ALLOWED_HOSTS=*` and restart to allow every host again. Redirects and the size limit are in code; to remove them, revert the code.

**Frontend origins:** set `ALLOWED_HOST=` (empty) and restart to block every browser origin, as in 2.2.0.

**Code back to 2.2.x:** the 2.2.x code reads `is_active`, so downgrade the migration first, clear the acronym cache, then deploy the old code:
```bash
alembic downgrade 5b7dea819fa4
redis-cli -n <REDIS_DB> --scan --pattern 'acronym:*' | xargs -r redis-cli -n <REDIS_DB> del
```
`active` rows get `is_active=true`; `pending`, `inactive` and `rejected` rows get `is_active=false`. The `status` and `source` values are lost.

The cache step is needed because Redis still holds the full forms of `pending` acronyms, and the 2.2.x code trusts the cache and reloads only active rows at startup; without it, unreviewed LLM acronyms keep changing search for up to `REDIS_CACHE_TTL` (24 hours). The 2.2.x code refills the cache with active acronyms when it starts. The pattern does not match the `acronym_llm_negative:*` keys, which the 2.2.x code never reads.
