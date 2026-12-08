"""Internal constant text for the vectorization service (never sent in API responses).

API error/success messages live in messages.py; this file holds everything else, such as
labels used only in log lines.

Usage: from app.constants import constants as const
"""

# Rollback log labels — shown in brackets on each delete/retry log line,
# so logs tell which flow removed the points.
ROLLBACK_REASON_PARTIAL_UPLOAD = "partial upload rollback"
ROLLBACK_REASON_OLD_VERSION_CLEANUP = "old version cleanup after replace"

# Payload key of the document theme. It is a top-level field, so a metadata update
# (PATCH /metadata) must not set a key with this name.
THEME_KEY = "theme"

# Record status and source values, shared by any table that has these columns.
# acronym_mapping uses them; they must match its ck_acronym_status / ck_acronym_source checks.
STATUS_ACTIVE = "active"
STATUS_PENDING = "pending"
STATUS_INACTIVE = "inactive"
STATUS_REJECTED = "rejected"
SOURCE_USER = "user"
SOURCE_LLM = "llm"


# =============================================================================
# Indexing status callbacks to the upload service (POST /documents with callback_url)
# =============================================================================

# Media.status values this service sends: PROCESSING when the background job starts, then
# COMPLETED or FAILED. Commons sets only QUEUED, when the file is saved.
INDEXING_STATUS_PROCESSING = "PROCESSING"
INDEXING_STATUS_COMPLETED = "COMPLETED"
INDEXING_STATUS_FAILED = "FAILED"
# Stages of a job, sent as failed_stage with FAILED; Commons writes it into the failure reason.
INDEXING_STAGE_PROCESSING = "PROCESSING"    # request checks and reading the file into chunks
INDEXING_STAGE_EMBEDDING = "EMBEDDING"      # embedding the chunks and writing them to Qdrant

# The callback sends INTERNAL_API_TOKEN in the header Commons sends it to this service in
# (internal_access_token), spelled with hyphens: proxies such as nginx drop headers with
# underscores by default, and Django reads both spellings as the same header.
COMMONS_CALLBACK_TOKEN_HEADER = "internal-access-token"
# Seconds to wait for Commons to answer one attempt, so a hung Commons can't stall the job.
COMMONS_CALLBACK_TIMEOUT_SECONDS = 10
# Tries per callback (PROCESSING, COMPLETED or FAILED).
COMMONS_CALLBACK_ATTEMPTS = 2
# Wait before the second try; doubles for any later try.
COMMONS_CALLBACK_FIRST_RETRY_WAIT_SECONDS = 2
# Longest failure reason sent to Commons; the full text stays in this service's log.
COMMONS_CALLBACK_REASON_MAX_CHARS = 2000


# =============================================================================
# Acronym search
# =============================================================================

ACRONYM_CACHE_KEY_PREFIX = "acronym"

ACRONYM_STATUSES = (STATUS_ACTIVE, STATUS_PENDING, STATUS_INACTIVE, STATUS_REJECTED)
# Pending rows (found by the LLM, not yet reviewed) are used in search too.
ACRONYM_SEARCHABLE_STATUSES = (STATUS_ACTIVE, STATUS_PENDING)
# Admin status changes (PATCH /api/acronyms/{acronym}/status): current status -> the statuses
# it may change to; any other change is refused. Rejected = the LLM was wrong about a pending row.
ACRONYM_STATUS_TRANSITIONS = {
    STATUS_PENDING: (STATUS_ACTIVE, STATUS_REJECTED),
    STATUS_ACTIVE: (STATUS_INACTIVE,),
    STATUS_INACTIVE: (STATUS_ACTIVE,),
    STATUS_REJECTED: (STATUS_ACTIVE,),
}
# Statuses that turn an acronym off; search skips them and the LLM is not asked about them again.
ACRONYM_TURNED_OFF_STATUSES = (STATUS_INACTIVE, STATUS_REJECTED)

# LLM fallback: Redis key of a word the LLM said is not an acronym. Separate from
# ACRONYM_CACHE_KEY_PREFIX, which search writes for every word not in the registry.
ACRONYM_LLM_NEGATIVE_CACHE_KEY_PREFIX = "acronym_llm_negative"
# LLM fallback: Redis counter of AI service calls, shared by all workers. Redis deletes it
# 60 s after the first call, so the count starts again from 0.
ACRONYM_LLM_CALL_COUNT_KEY = "acronym_llm_calls"
ACRONYM_LLM_CALL_COUNT_WINDOW_SECONDS = 60
# Shorter words are never candidates; one letter is too ambiguous to expand.
ACRONYM_CANDIDATE_MIN_LETTERS = 2
# The tool the LLM must call to give its answer.
ACRONYM_LLM_TOOL_NAME = "report_acronym_expansions"
# Cap on the answer length; a real answer for a few words is about 100 tokens.
ACRONYM_LLM_MAX_TOKENS = 1024

# ACRONYM_SEARCH_METHOD values: one text with the meanings written in, or one text per meaning.
ACRONYM_SEARCH_METHOD_INLINE = "inline"
ACRONYM_SEARCH_METHOD_DUAL_QUERY = "dual_query"
ACRONYM_SEARCH_METHODS = (ACRONYM_SEARCH_METHOD_INLINE, ACRONYM_SEARCH_METHOD_DUAL_QUERY)

# Bulk-upload CSV column names (spec §7)
ACRONYM_CSV_COLUMN_ACRONYM = "acronym"
ACRONYM_CSV_COLUMN_EXPANSIONS = "expansions"
ACRONYM_CSV_COLUMN_DESCRIPTION = "description"
ACRONYM_CSV_COLUMN_IS_ACTIVE = "is_active"
ACRONYM_CSV_COLUMNS = (
    ACRONYM_CSV_COLUMN_ACRONYM,
    ACRONYM_CSV_COLUMN_EXPANSIONS,
    ACRONYM_CSV_COLUMN_DESCRIPTION,
    ACRONYM_CSV_COLUMN_IS_ACTIVE,
)
# Largest ACRONYM_BULK_UPLOAD_BATCH_SIZE: 6 values per row, and Postgres allows at most
# 65,535 values per statement.
ACRONYM_BULK_UPLOAD_MAX_BATCH_SIZE = 10000

# Acronym matching patterns; changing one changes matching.
# Non-letters stripped from a query word: "D.I.E.T." -> "DIET", "PTM2024" -> "PTM".
ACRONYM_NON_LETTER_PATTERN = r"[^A-Za-z]"
# One word in a title, summary or expansion.
WORD_TOKEN_PATTERN = r"[A-Za-z0-9]+"
# One word of an uploaded acronym key (keys are stored uppercase).
ACRONYM_KEY_WORD_PATTERN = r"[A-Z]+"
# A whole uploaded key: 1 to N words of ACRONYM_KEY_WORD_PATTERN, one space between them.
ACRONYM_KEY_TEMPLATE = r"^{word}(?: {word}){{0,{max_extra_words}}}$"
# Finding an acronym in the query text, in every shape detection accepts:
# between the letters of one word ("D.I.E.T.", "d i e t"),
ACRONYM_LETTER_GAP_PATTERN = r"(?:[^A-Za-z0-9\s]*|\s+)"
# between the words of a multi-word acronym ("R.T.E. Act"),
ACRONYM_WORD_GAP_PATTERN = r"[^A-Za-z0-9\s]*\s+[^A-Za-z0-9\s]*"
# and around the acronym: not inside a word, optional plural "S", digits on either side kept.
ACRONYM_MATCH_TEMPLATE = r"(?<![A-Za-z])(?P<lead>\d*)(?:{alternatives})S?(?P<digits>\d*)(?![A-Za-z])"


# =============================================================================
# Required environment variables (checked at startup, as in samiksha-service's envVariables.js)
# =============================================================================

# Name -> message shown when it is empty. A new required variable needs only a line here.
REQUIRED_ENV_VARIABLES = {
    "INTERNAL_API_TOKEN": "Required internal access token",
}
