# Acronym search — design notes

How acronym search works today, where the code is, and why it works that way.
Code comments stay short and point here. In the code, every acronym-specific spot
has a `# Acronym:` comment, and every acronym log line starts with `[ACRONYM]`.

## Where the code is

| File | What it does |
|---|---|
| `app/services/acronym_search.py` | Detects acronyms in a query and builds the texts the query is searched with |
| `app/services/acronym_service.py` | The `acronym_mapping` table and its Redis cache: lookup, warm-up, upload, saving LLM acronyms |
| `app/services/acronym_candidates.py` | LLM fallback: finds query words that may be acronyms missing from the registry; reads and writes the LLM negative cache |
| `app/services/acronym_llm.py` | LLM fallback: calls the AI service, cleans the answer; saves the LLM acronyms and adds them to search |
| `app/services/acronym_llm_prompts.py` | LLM fallback: system prompt, user message template, tool schema and forced tool choice (as in commons `search/prompts.py`) |
| `app/core/clients/ai_service_client.py` | `POST /v1/chat` to the AI service, one try |
| `app/services/prioritized_search_service.py` | The search; acronym steps are `if acronym_query:` blocks |
| `app/validations/acronym.py` | Checks for the bulk upload CSV (header and rows) |
| `app/validations/generic.py` | Token comparison and the startup check of required environment variables |
| `app/api/v1/endpoints/acronyms.py` | `GET /api/acronyms`, `POST /api/acronyms/bulkUpload`, and the admin `PATCH /api/acronyms/{acronym}/status` route |
| `app/constants/constants.py`, `messages.py` | Regex patterns, method names, CSV columns; API messages |

## Search flow

For `POST /api/documents/search`, in order:

1. **Clean the query**, as for any query (`preprocess_query`).
2. **Build the acronym query** (`build_acronym_query`), only when
   `ACRONYM_SEARCH_ENABLED` is true. It detects acronyms; with none it returns
   `None` and the rest of the search is the normal search, unchanged.
3. **Search** with the texts it built: the semantic (dense) texts and the keyword
   (BM25) text or texts, all in one Qdrant batch call. When several texts score the
   same chunk for the same field, the higher score is kept (`max()`). Every search
   logs `Dense query` and `Sparse query` (the texts sent to Qdrant); an acronym query
   also logs its method (`[ACRONYM] searching with the inline texts …`).
4. **Rank** as for any query.
5. **Boost** (hybrid mode only): the normal title/summary boosts for the query as
   typed, plus the expansion boosts for the query with the acronym written out.
6. **Add back** title/summary matches that the score threshold dropped.
7. **Respond** with `acronym_info`, and the debug fields when
   `include_scoring_debug` is true.

## Detection (`detect_acronyms`)

Every word of 2+ letters, and every run of 2 to `ACRONYM_MAX_PHRASE_WORDS` words,
is looked up in the dictionary in one batch. The dictionary decides what is an
acronym, so a normal word only matches if it is also a registered acronym.

- **Any case.** The commons media API lowercases queries, so "diet" must find DIET.
- **Stopwords are still looked up.** BE, ME and SO are acronyms and stopwords at
  the same time; other stopwords are not in the dictionary and resolve to nothing.
  The query clean-up keeps a detected acronym even when it is a stopword
  (`preprocess_query(..., keep_words=...)`), so it can still be written out.
- **Multi-word keys** ("RTE ACT", "PM SHRI") are found through the word runs. A run
  that contains a word with no letters ("&", "2024") is skipped, so two words that
  are not next to each other are never joined.
- **Plurals.** A word ending in "S" that is not found ("DIETS") is tried once
  without the S ("DIET") and reported under the singular key.
- **Dotted initialisms.** Commons turns "D.I.E.T." into "d i e t", so a run of
  single letters is also tried joined ("DIET"). Side effect: "a i" can join into "AI".
- **Digits and punctuation are removed per word**: "PTM2024" and "PTM's" find PTM.
- **Only the first `ACRONYM_MAX_QUERY_WORDS` (30) words** are checked. Each word adds
  up to `ACRONYM_MAX_PHRASE_WORDS` lookups and cache entries, so a very long query
  would otherwise mean unbounded Redis and Postgres work.
- **Entries with no expansions are dropped**, so the search never sees one.

## Building the search texts (`build_acronym_query`)

It returns an `AcronymQuery`:

| Field | Used for |
|---|---|
| `dense_texts` | Semantic search |
| `sparse_text` | One keyword search: the query as typed plus the words of every meaning |
| `sparse_texts` | One keyword search per text (or `None` when nothing was written out) |
| `written_out` | The query with each acronym written out, one per meaning, for the expansion boosts |

**The method** (`ACRONYM_SEARCH_METHOD`):

- **`inline`** (default): one semantic text with every meaning written next to its
  acronym, then cleaned like any query: "PTM documents" → "PTM (Parent Teacher
  Meeting) documents" → "ptm parent teacher meeting documents". An acronym with
  two meanings gets both: "MIP (Micro Improvement Project, Micro Improvement Plan)".
- **`dual_query`**: the cleaned query plus one text per meaning, each searched
  separately: "ptm documents", "Parent Teacher Meeting documents". At most
  `ACRONYM_MAX_DENSE_VARIANTS` texts, the query included.

**Keyword search** (both methods): one keyword search per text ("diet", then
"District Institute of Education and Training"), not capped; each chunk keeps its
higher raw BM25 score. When nothing is written out (the query already spells the
meaning out), one keyword search uses `sparse_text`.

**Writing an acronym out** (`_acronym_substitution_pattern`, `_expand_match`):

- One regex finds every detected acronym in one pass, so a meaning that contains
  another acronym is never replaced again. Longest key first ("RTE ACT" before "RTE").
- It accepts the same shapes as detection: letters split by punctuation or single
  spaces ("D.I.E.T.", "d i e t"), multi-word keys ("R.T.E. Act"), a plural "S".
- Letters next to an acronym block a match ("ptmabc", "dietary").
- Digits next to it are kept as their own word: "ptm2024" → "Parent Teacher Meeting
  2024", "123ptm" → "123 Parent Teacher Meeting".
- An acronym is **not** written out when the query already spells its meaning out
  (`_phrase_in_text`), so the meaning is not added twice. Every content word of the
  meaning must be in the query, each matched to its own word, so a repeated word
  must appear as often ("mbbs bachelor medicine surgery" does not spell out
  "Bachelor of Medicine and Bachelor of Surgery"). Word forms match by prefix
  ("institute" ~ "institutes"), limited by `ACRONYM_MIN_PREFIX_MATCH_LEN` and
  `ACRONYM_PREFIX_SUFFIX_CAP` ("tests" ~ "test", but not "testimony").
- An empty mapping is rejected (`ValueError`): its pattern would match bare digits.

The regex pieces are constants: `ACRONYM_MATCH_TEMPLATE`, `ACRONYM_LETTER_GAP_PATTERN`,
`ACRONYM_WORD_GAP_PATTERN`.

## Boosts and add-back (acronym queries)

final score = score before boosts × every multiplier that applies, capped at 1.0.

| Multiplier | When |
|---|---|
| `EXACT_TITLE_BOOST` / `PARTIAL_TITLE_BOOST` (any query) | The title equals / contains the query as typed |
| `ACRONYM_EXPANSION_EXACT_TITLE_BOOST` (1.7) / `..._PARTIAL_TITLE_BOOST` (1.3) | The title equals / contains a written-out query |
| `EXACT_SUMMARY_BOOST` / `PARTIAL_SUMMARY_BOOST` (any query) | The same for the summary |
| `ACRONYM_EXPANSION_EXACT_SUMMARY_BOOST` (1.4) / `..._PARTIAL_SUMMARY_BOOST` (1.2) | The same for the summary |

- For "PTM": "Parent Teacher Meeting" as a title gets 1.7, "Parent Teacher
  Meeting Guidelines" 1.3, "PTM Guidelines" the normal 1.5. A title with both forms
  gets both (1.5 × 1.3). Word order and plurals are not matched.
- **One scroll per field, no extra Qdrant call.** The title (and summary) scroll
  matches the query as typed OR any written-out query; each document is then
  classified against both in Python.
- **Add-back.** Title/summary matches that the threshold dropped are added with the
  floor score `min(max(0.15 × boost, threshold), 1.0)`: title matches first, then
  expansion-title, summary, expansion-summary; a document is added once.
- **Semantic mode** (`search_mode="semantic"`, or `HYBRID_SEARCH_ENABLED=false`):
  no boosts and no add-back, but the search still uses the acronym texts.
- 1.0 turns a boost off; a value below 1.0 stops the service at startup.

**Response.** `acronym_info`: `enabled`, `detected`, `method`, `method_description`
(`semantic`, `keyword`, `boosting`),
and when found the `mapping` and the `ambiguous` acronyms (two or more meanings).
Debug only: `title_expansion_multiplier`, `summary_expansion_multiplier`,
`title_expansion_match`, `summary_expansion_match`, and in
`scoring_context` the expansion boosts.

## Cache (`acronym_service`)

`get_expansions_batch`: one Redis `MGET` for all candidates, then one Postgres
query for the misses, then a write back.

| Cached value | Meaning | TTL |
|---|---|---|
| A JSON list | The acronym's meanings | `REDIS_CACHE_TTL` (24 h) |
| `null` | Not an acronym | `REDIS_NEGATIVE_CACHE_TTL` (1 h) |
| `null` after a Postgres error | Treated as not found for now | `REDIS_DB_ERROR_CACHE_TTL` (30 s) |

- **Write back uses `SET NX`**, so a value an upload wrote after our read is kept.
- **A broken value** (not JSON, or the wrong shape) is a miss: Postgres answers and
  the key is deleted; the next lookup refills it.
- **Full load** (`load_acronym_cache`, at startup and after each upload) writes every
  active and pending acronym and overwrites existing keys, so it also repairs keys changed
  outside the upload API (a migration, a SQL fix). A failed load is logged; the service
  still starts.
- **Only `active` and `pending` rows** are read by the lookup and the full load;
  `inactive` and `rejected` rows are never used in search.
- **Redis down**: lookups go to Postgres. **Postgres down**: acronyms are treated as
  not found, and search keeps working.

## Bulk upload (`POST /api/acronyms/bulkUpload`)

Needs the `internal_access_token` header when `INTERNAL_TOKEN_ENFORCED=true`. Bad rows
go to `errors`; the other rows are saved in one transaction.

1. **File:** at most `ACRONYM_BULK_UPLOAD_MAX_SIZE_MB` (413 otherwise), UTF-8; an
   Excel BOM is removed.
2. **Header** (`validate_csv_header`): names are trimmed and lowercased. Duplicate or
   unknown columns reject the file (400), so a typo such as `is_actve` cannot
   silently save a row as active. `acronym` and `expansions` are required. A column
   with no name (a trailing comma) also rejects the file.
3. **Each row** (`validate_acronym_row`): as many fields as the header (an unquoted
   comma would shift values); an acronym of letters only, 1 to
   `ACRONYM_MAX_PHRASE_WORDS` words, at most 32 characters, one word of at least 2
   letters; `is_active` empty, `true` or `false`; expansions required for active rows.
4. **Batch rules** (`bulk_upsert`): a repeated acronym: the last row wins.
   `is_active=false` only turns an existing acronym off and keeps its stored
   expansions and description, so the row needs only the key (given expansions are
   ignored). An unknown acronym is a row error; an acronym cannot be added as inactive.
5. **Save:** in batches of `ACRONYM_BULK_UPLOAD_BATCH_SIZE` rows (200), in one
   transaction; Postgres accepts at most 65,535 values per statement. Active rows are
   upserted with `status = active`, and created vs updated comes from
   `RETURNING (xmax = 0)`. An upsert of an existing row also sets `source = user`, so a
   user upload takes over a row the LLM found. Inactive rows are one
   `UPDATE ... SET status = 'inactive'`; an acronym it does not find is a row error.
6. **Cache:** the keys of all uploaded acronyms are deleted, then every active and
   pending acronym is loaded again. Deactivated keys stay deleted, so the next lookup reads
   Postgres. If the delete or the load fails, `cache_refreshed` is `false`; the rows
   are saved either way.

A database error returns 503 or 500 and says the outcome is unconfirmed; retrying
the same file is safe, because it is an upsert.

## Admin review (`PATCH /api/acronyms/{acronym}/status`)

For admins to review the acronyms the LLM found, and to turn any acronym off or back on.
Body: `{"status": "<new status>"}`. Same token check as the other acronym routes
(`internal_access_token` when `INTERNAL_TOKEN_ENFORCED=true`). `{acronym}` is the key in
any case; extra spaces in a multi-word key are ignored. One endpoint, not one per action,
so all allowed changes are in one table and an acronym can be turned back on without a CSV.

| Current status | Allowed new status |
|---|---|
| `pending` | `active` (approve), `rejected` (the LLM was wrong) |
| `active` | `inactive` (soft delete; the row stays) |
| `inactive` | `active` |
| `rejected` | `active` |

1. **Change** (`change_acronym_status`): the row is read with `SELECT ... FOR UPDATE`,
   so two changes to the same acronym run one after the other. An unknown status gets
   `400`; a change not in the table gets `409` and changes nothing; an unknown acronym
   gets `404`. The table is `ACRONYM_STATUS_TRANSITIONS` in `constants.py`.
2. **Cache:** after the commit, the acronym's lookup key is deleted, so the next search
   reads the new status from Postgres. A change to `inactive` or `rejected`
   (`ACRONYM_TURNED_OFF_STATUSES`) also writes the LLM negative cache, so the next search
   does not ask the LLM about the word.
3. **Response:** `previous_status`, `cache_refreshed` and the row (`item`, same fields
   as `GET /api/acronyms`). If the cache step fails, `cache_refreshed` is `false`, and
   search can use the old status until the key expires (`REDIS_CACHE_TTL`, 24 h); the
   status change is saved either way.

A database error returns 500. Bulk upload can also change a status: `is_active=true`
sets `active` (and `source=user`), `is_active=false` sets `inactive` from any status.

`GET /api/acronyms` also takes `status` (`active`, `pending`, `inactive` or `rejected`);
`status=pending` is the review list. Any other value gets `400`.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `ACRONYM_SEARCH_ENABLED` | `true` | Master switch; off gives the normal search |
| `ACRONYM_SEARCH_METHOD` | `inline` | `inline` or `dual_query`; empty means `inline` |
| `ACRONYM_MAX_DENSE_VARIANTS` | `3` | `dual_query`: semantic texts per query, the query included |
| `ACRONYM_MAX_PHRASE_WORDS` | `4` | Longest acronym in words (detection and upload) |
| `ACRONYM_MAX_QUERY_WORDS` | `30` | Words of the query checked for acronyms |
| `ACRONYM_CANDIDATE_ZIPF_THRESHOLD` | `4.0` | LLM fallback: words with a Zipf score at or above this are not candidates |
| `ACRONYM_LLM_ENABLED` | `false` | LLM fallback: ask the AI service about candidates during search |
| `ACRONYM_LLM_TIMEOUT_SECONDS` | `5` | Longest wait for the AI service |
| `ACRONYM_LLM_MAX_EXPANSIONS` | `3` | Most full forms kept per acronym from the LLM |
| `ACRONYM_LLM_TEMPERATURE` | empty | Temperature sent to the AI service (0 to 2); empty means not sent, needed for Claude Haiku 5.5 and newer |
| `ACRONYM_LLM_NEGATIVE_CACHE_TTL` | `604800` | Seconds a word is not sent to the LLM again (7 days) |
| `ACRONYM_LLM_MAX_CALLS_PER_MINUTE` | `30` | Most AI service calls per minute, all workers together |
| `AI_SERVICE_BASE_URL`, `AI_SERVICE_TOKEN`, `AI_SERVICE_TENANT_ID`, `AI_SERVICE_PROVIDER`, `AI_SERVICE_MODEL` | — | AI service gateway; required when `ACRONYM_LLM_ENABLED=true` |
| `ACRONYM_MIN_PREFIX_MATCH_LEN` | `4` | Shortest word that may prefix-match a meaning word |
| `ACRONYM_PREFIX_SUFFIX_CAP` | `3` | Most extra letters in a prefix match |
| `ACRONYM_EXPANSION_EXACT_TITLE_BOOST` | `1.7` | Title equals a written-out query |
| `ACRONYM_EXPANSION_PARTIAL_TITLE_BOOST` | `1.3` | Title contains a written-out query |
| `ACRONYM_EXPANSION_EXACT_SUMMARY_BOOST` | `1.4` | Summary equals a written-out query |
| `ACRONYM_EXPANSION_PARTIAL_SUMMARY_BOOST` | `1.2` | Summary contains a written-out query |
| `ACRONYM_BULK_UPLOAD_MAX_SIZE_MB` | `5` | Largest CSV accepted |
| `ACRONYM_BULK_UPLOAD_BATCH_SIZE` | `200` | Rows saved per database statement (1 to 10000) |
| `INTERNAL_API_TOKEN` | — (required) | Secret for the acronym endpoints, checked when `INTERNAL_TOKEN_ENFORCED=true` |
| `CACHE_ENABLED` | `true` | Use Redis for acronym lookups |
| `REDIS_DB` | `2` | Redis database (commons uses 0) |
| `REDIS_CACHE_TTL` | `86400` | Seconds a found acronym stays cached |
| `REDIS_NEGATIVE_CACHE_TTL` | `3600` | Seconds a "not an acronym" stays cached |
| `REDIS_DB_ERROR_CACHE_TTL` | `30` | Seconds a miss after a Postgres error stays cached |
| `REDIS_SOCKET_CONNECT_TIMEOUT`, `REDIS_SOCKET_TIMEOUT` | `1` | Seconds before a Redis call gives up |
| `POSTGRES_CONNECT_TIMEOUT` | `3` | Seconds to open a Postgres connection |
| `POSTGRES_STATEMENT_TIMEOUT_MS` | `5000` | Longest query on Postgres |

**At startup the service stops** if `INTERNAL_API_TOKEN` is not set (the list is
`REQUIRED_ENV_VARIABLES` in `app/constants/constants.py`), `ACRONYM_SEARCH_METHOD` is
unknown, an expansion boost is below 1.0, a cache TTL is 0 or less,
`ACRONYM_CANDIDATE_ZIPF_THRESHOLD` is 0 or less, `ACRONYM_LLM_ENABLED=true` with an
empty `AI_SERVICE_*` value or with `CACHE_ENABLED=false`, `ACRONYM_LLM_TIMEOUT_SECONDS` is 0 or less,
`ACRONYM_LLM_MAX_EXPANSIONS` or `ACRONYM_LLM_MAX_CALLS_PER_MINUTE` is below 1,
`ACRONYM_LLM_TEMPERATURE` is not empty and not a number from 0 to 2, `ACRONYM_BULK_UPLOAD_BATCH_SIZE` is
outside 1 to 10000, or the `translations` table cannot be created.

## Database

- `acronym_mapping`: `id` (identity, primary key), `acronym` (unique, uppercase, up
  to 32 characters), `expansions` (JSON list), `description`, `status`, `source`,
  `created_by` / `updated_by` (`SYSTEM` for now), `created_at`, `updated_at`.
- `status`: `active`, `pending` (found by the LLM, not reviewed), `inactive` or
  `rejected`. `source`: `user` (bulk upload or seed CSV) or `llm`. Check constraints
  allow only these values; the names are in `app/constants/constants.py`.
- The bulk-upload CSV keeps its `is_active` column: `true` saves `active` and `false`
  saves `inactive`. `GET /api/acronyms` has only `status`, as a filter and in each item.
- Migrations: `fcd65d39a795` is the starting point; `f13a664a31b6` creates
  `acronym_mapping` and loads `data/acronyms.csv`; `5b7dea819fa4` converts tables made
  by earlier versions of `f13a664a31b6`; `977c1515a8e6` replaces `is_active` with
  `status` and `source` (`true` -> `active`, `false` -> `inactive`, all `user`). The
  deploy runs `alembic upgrade head` before restarting the service.
- The `translations` table predates Alembic and is created by `init_db()` at startup.

## LLM fallback

Finds acronyms missing from the registry with an LLM, uses them in the same search,
and saves them, so only the first search for a new acronym waits for the LLM. Only when `ACRONYM_LLM_ENABLED=true` (default `false`), `build_acronym_query` calls
`add_llm_expansions` (`app/services/acronym_llm.py`) after detection.

**Candidate detection** (`find_acronym_candidates` in `app/services/acronym_candidates.py`).
Every rule removes words, so that few words reach the LLM. For each of the first
`ACRONYM_MAX_QUERY_WORDS` words of the query:

1. Keep only its letters, lowercase: `(NEP)` -> `nep`, `D.I.E.T.` -> `diet`. A run of
   single letters is also checked joined, as in detection: commons sends `P.F.M.S.` as
   `p f m s`, which is checked as `pfms` (`join_single_letter_runs` in `app/utils/generic.py`).
2. Drop it if it has fewer than 2 letters, or is a stopword (spaCy's list, as in detection).
3. Drop it if it is a common English word: Zipf score (`wordfreq`) at or above
   `ACRONYM_CANDIDATE_ZIPF_THRESHOLD` (4.0).
4. Drop it if detection already found it in the registry: the word itself, its
   singular ("DIETS"), or one word of a multi-word key ("RTE ACT").
5. Drop it if it is in the LLM negative cache.

**LLM negative cache:** Redis keys `acronym_llm_negative:<WORD>`, for words the LLM
said are not acronyms and words an admin turned off (see Saving the answer). They stay
for `ACRONYM_LLM_NEGATIVE_CACHE_TTL` (7 days). It is separate from the `null` entries
in the lookup cache, because search writes those for every word not in the registry.
If the Redis read fails, the query gets no candidates, so a Redis outage does not send
every word to the LLM. `CACHE_ENABLED=false` would leave no negative cache, so the
service does not start with it when `ACRONYM_LLM_ENABLED=true`.

**AI service call** (`ask_llm_for_expansions`). The candidates go to the AI service
(the LLM gateway commons uses) in one `POST /v1/chat` request
(`app/core/clients/ai_service_client.py`), with the query for context:

- The system prompt (same structure as the commons search prompt: numbered rules,
  examples, a final check list) asks, for each candidate, if it is an acronym in
  Indian school education, and for at most `ACRONYM_LLM_MAX_EXPANSIONS` official full
  forms: national-level meanings first, then state-level ones. The answer is saved
  for the word and reused by every later search, so it must not depend on one query:
  the AI answers as for the word alone and gives every common school-education
  meaning, most used first; the query only helps read the word and never chooses,
  drops or orders a meaning (search ranks against each query). Normal words, names, places, products, typos, other-field acronyms,
  meanings of one school or district only, and unsure words must be marked as not
  acronyms; standard units every district or block has (such as block resource
  centres) are allowed. The query is sent as untrusted data.
- The answer is a forced tool call, `report_acronym_expansions`:
  `{"results": [{"word": "NIPUN", "is_acronym": true, "expansions": ["..."]}]}`.
  If the model writes the JSON in the message text instead, that is read too.
- The answer is cleaned: words we did not ask about are dropped; a second answer for
  the same word is dropped (the first usable one wins); full forms are
  trimmed, deduplicated (any case) and capped; a full form equal to the word is dropped.
  The result is `{word: full forms}`, where `[]` means "not an acronym".
- The found acronyms are added to the detected ones, so the same search writes them out.
- One try, no retry, `ACRONYM_LLM_TIMEOUT_SECONDS` (5 s) at most, and at most 1024
  answer tokens. A timeout, a
  connection error, a status other than 200, a body that is not JSON, or an answer
  with no usable tool call only logs a warning (`[ACRONYM_LLM]`); the search goes on
  with the registry acronyms. Nothing is saved, so a later search asks again.
- Call limit: at most `ACRONYM_LLM_MAX_CALLS_PER_MINUTE` (30) calls per minute, all
  workers and pods together. Each call adds 1 to the Redis counter `acronym_llm_calls`;
  Redis deletes it 60 s after the first call, so the count starts again from 0. Over the
  limit, or if Redis fails, the search goes on without the LLM, as after a timeout, and
  logs a warning. The search route waits for the call (up to 5 s per call), so the limit protects
  search too: 30 calls at once hold fewer threads than one worker has (about 40).
  The limit is for the whole service, not per caller.

**Saving the answer** (`add_llm_expansions`, before the search uses it):

1. Found acronyms are inserted into `acronym_mapping` with `status=pending` and
   `source=llm` (`save_llm_acronyms`, one statement, `ON CONFLICT DO NOTHING`).
   The LLM never changes an existing row.
2. The lookup cache key of each inserted acronym is deleted. Detection in this same
   search cached `null` ("not an acronym") for it, so the next search would miss it.
   After the delete, the next lookup reads the pending row from Postgres and caches it.
3. An acronym that was not inserted already has a row. Detection did not find it, so
   the row is `inactive` or `rejected`: an admin turned it off. It is not used in
   this search.
4. Words the LLM said are not acronyms, and the turned-off words from step 3, go to
   the LLM negative cache.

If the insert fails (Postgres down), the answer is still used in this search, and a
later search asks the LLM again. If the Redis write fails, the words are asked again
in a later search.

## Known limits

- **Common words that are also acronyms.** "me", "be" and "so" are matched in any
  case, so "show me library books" is searched as ME (Master of Engineering) too.
- **Acronyms after word 30** are not detected; the words are still searched.
- **Two uploads of the same acronym at the same moment**, or an upload while a pod
  loads the cache, can leave the older value in the cache until a re-upload or restart.
- **A search running during an upload** can read the old meaning just before the
  commit and write it back just after the cache delete. A deactivated acronym can
  then stay on until its cache entry expires (`REDIS_CACHE_TTL`, 24 h) or the next
  upload. Uploads are rare, so this is accepted.
- **A frozen Postgres server** (connection open, no answer) can make a search wait:
  `statement_timeout` is enforced by the server, so it cannot help there.
- **LLM negative cache lives in Redis only.** A Redis restart clears it, so those
  words are sent to the LLM once more.
- **A stale lookup cache** (the delete in Saving the answer step 2 failed, or two pods
  ask about the same word at once) can make an LLM acronym look turned off. It is then
  missing from search until its `null` lookup entry expires (`REDIS_NEGATIVE_CACHE_TTL`,
  1 h); after that the pending row is found again.
- **Meanings with a repeated word** (MBBS: "Bachelor of ... Bachelor of ..."): a query
  that types the word once is not seen as spelling the meaning out, so the meaning
  is added, and can appear twice in the search text.
