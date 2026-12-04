# Release 2.3.0 — API Access Token for Selected Routes, Acronym Status and Source

## Table of Contents

- [Release 2.3.0 — API Access Token for Selected Routes, Acronym Status and Source](#release-230--api-access-token-for-selected-routes-acronym-status-and-source)
  - [Table of Contents](#table-of-contents)
  - [What's New](#whats-new)
  - [New Configuration](#new-configuration)
  - [Dependencies](#dependencies)
  - [Deployment](#deployment)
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

**Acronym registry (first part of the LLM fallback)**

- **`status` and `source` columns replace `is_active`** in `acronym_mapping` (migration `977c1515a8e6`):
  - `status`: `active`, `pending` (found by the LLM, not reviewed), `inactive` or `rejected`.
  - `source`: `user` (bulk upload or seed CSV) or `llm`.
  - Existing rows: `is_active=true` becomes `active`, `false` becomes `inactive`; all get `source=user`.
- **Search reads `active` and `pending` rows** (Redis and Postgres); `inactive` and `rejected` rows are never used.
- **Bulk upload is unchanged for callers.** The CSV keeps its `is_active` column: `true` saves `status=active, source=user` (this also takes over a row the LLM found), `false` saves `status=inactive`.
- **`GET /api/acronyms`:** each item keeps `is_active` (`true` when status is `active`) and adds `status` and `source`. The `is_active` filter: `true` = status `active`, `false` = any other status. New `status` filter (`active`, `pending`, `inactive` or `rejected`); `status=pending` lists the acronyms waiting for review.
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
| `ACRONYM_LLM_ENABLED` | `false` | LLM fallback: ask the AI service about acronym candidates during search. |
| `ACRONYM_LLM_TIMEOUT_SECONDS` | `5` | Longest time a search waits for the AI service. Must be above 0. |
| `ACRONYM_LLM_MAX_EXPANSIONS` | `3` | Most full forms kept per acronym from one LLM answer. Must be 1 or more. |
| `ACRONYM_LLM_NEGATIVE_CACHE_TTL` | `604800` | Seconds (7 days) a word the AI service called "not an acronym" is not sent to it again. Must be above 0. |
| `AI_SERVICE_BASE_URL`, `AI_SERVICE_TOKEN`, `AI_SERVICE_TENANT_ID`, `AI_SERVICE_PROVIDER`, `AI_SERVICE_MODEL` | — | AI service gateway (the one commons uses). Required when `ACRONYM_LLM_ENABLED=true`; the service does not start if one is empty. |

`INTERNAL_API_TOKEN` (from 2.2.0) is the token value for this check. It is still required: the service does not start without it.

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

---

## Rollback

**Token check — flag off:** set `INTERNAL_TOKEN_ENFORCED=false` and restart. Routes behave as in 2.2.0.

**Code back to 2.2.x:** the 2.2.x code reads `is_active`, so downgrade the migration first, then deploy the old code:
```bash
alembic downgrade 5b7dea819fa4
```
`active` rows get `is_active=true`; `pending`, `inactive` and `rejected` rows get `is_active=false`. The `status` and `source` values are lost.
