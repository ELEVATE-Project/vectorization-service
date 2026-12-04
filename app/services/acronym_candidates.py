"""LLM fallback, step 1: find words in a query that may be acronyms missing from the registry.

Only these candidates are sent to the LLM, so every rule here removes words to keep LLM
calls few. Design: release-doc/acronym-design-notes.md, LLM fallback.
"""
import logging
import re
from typing import Iterable, List

# Same stopword list as acronym detection.
from spacy.lang.en.stop_words import STOP_WORDS
from wordfreq import zipf_frequency

from app.config import settings
from app.constants import constants as const
from app.core.clients import cache_client
from app.utils.generic import join_single_letter_runs

logger = logging.getLogger(__name__)

# Letters only, as in acronym detection: "(NEP)" -> "NEP", "D.I.E.T." -> "DIET".
_NON_LETTER_RE = re.compile(const.ACRONYM_NON_LETTER_PATTERN)


def find_acronym_candidates(query: str, registry_hits: Iterable[str]) -> List[str]:
    """Return the words of `query` that may be unknown acronyms, uppercase, in query order;
    runs of single letters ("p f m s") are checked joined, after the other words.

    `registry_hits` are the acronym keys detect_acronyms found in the same query.
    A word is dropped when it is shorter than ACRONYM_CANDIDATE_MIN_LETTERS letters, a
    stopword, a common English word (Zipf), already in the registry, or in the LLM negative cache.
    """
    if not query or not query.strip():
        return []

    # Each word of a multi-word key counts as known: "RTE ACT" -> RTE, ACT.
    known_words = set()
    for acronym in registry_hits:
        known_words.update(acronym.upper().split())

    query_words = query.split()[:settings.ACRONYM_MAX_QUERY_WORDS]
    cleaned_words = [_NON_LETTER_RE.sub("", raw_word).lower() for raw_word in query_words]
    # Commons sends "P.F.M.S." as "p f m s"; also check the letters joined ("pfms").
    joined_words = [joined_word.lower() for joined_word in join_single_letter_runs(cleaned_words)]

    candidates: List[str] = []
    for word in cleaned_words + joined_words:
        if len(word) < const.ACRONYM_CANDIDATE_MIN_LETTERS:
            continue
        if word in STOP_WORDS:
            continue
        if zipf_frequency(word, "en") >= settings.ACRONYM_CANDIDATE_ZIPF_THRESHOLD:
            continue

        candidate = word.upper()
        if candidate in known_words:
            continue
        is_plural_of_known = candidate.endswith("S") and candidate[:-1] in known_words
        if is_plural_of_known:
            continue
        if candidate in candidates:
            continue
        candidates.append(candidate)

    return _remove_llm_rejected(candidates)


def _remove_llm_rejected(candidates: List[str]) -> List[str]:
    """Drop candidates the LLM already said are not acronyms, with one Redis read.

    If Redis fails, returns no candidates: an outage must not send every word to the LLM.
    """
    if not candidates or not settings.CACHE_ENABLED:
        return candidates

    keys = [f"{const.ACRONYM_LLM_NEGATIVE_CACHE_KEY_PREFIX}:{candidate}" for candidate in candidates]
    try:
        cached_values = cache_client.get_many(keys)
    except Exception as e:
        logger.warning(
            f"[ACRONYM_LLM] LLM negative cache read failed for {len(keys)} word(s), "
            f"skipping the LLM fallback for this query: {e}"
        )
        return []

    remaining_candidates = []
    for candidate, cached in zip(candidates, cached_values):
        if cached is not None:
            continue
        remaining_candidates.append(candidate)
    return remaining_candidates


def remember_llm_rejected(words: List[str]) -> None:
    """Write `words` to the LLM negative cache, so they are not sent to the LLM again for a while.

    A Redis error only logs a warning; the words are then asked again in a later search.
    """
    if not words or not settings.CACHE_ENABLED:
        return

    writes = {}
    for word in words:
        key = f"{const.ACRONYM_LLM_NEGATIVE_CACHE_KEY_PREFIX}:{word}"
        writes[key] = ("1", settings.ACRONYM_LLM_NEGATIVE_CACHE_TTL)
    try:
        cache_client.set_many(writes)
    except Exception as e:
        logger.warning(f"[ACRONYM_LLM] LLM negative cache write failed for {words}: {e}")
