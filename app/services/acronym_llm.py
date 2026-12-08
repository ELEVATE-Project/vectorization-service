"""LLM fallback, step 2: ask the AI service for the full forms of acronym candidates.

Search uses the answer at once, and saves it for later searches. Any failure only logs
a warning, and search goes on with the registry acronyms. Design: release-doc/acronym-design-notes.md, LLM fallback.
"""
import json
import logging
from typing import Any, Dict, List, Optional

from app.config import settings
from app.constants import constants as const
from app.core.clients import ai_service_client, cache_client
from app.services.acronym_candidates import find_acronym_candidates, remember_llm_rejected
from app.services.acronym_llm_prompts import (
    ACRONYM_LLM_TOOL,
    ACRONYM_LLM_TOOL_CHOICE,
    SYSTEM_PROMPT,
    USER_MESSAGE_TEMPLATE,
)
from app.services.acronym_service import save_llm_acronyms

logger = logging.getLogger(__name__)


def add_llm_expansions(query: str, detected: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """Add the acronyms the LLM finds in `query` to `detected` (registry acronyms) and return it.

    Found acronyms are saved as pending rows; the other words go to the LLM negative cache.
    """
    candidates = find_acronym_candidates(query, detected.keys())
    if not candidates:
        return detected

    llm_expansions = ask_llm_for_expansions(query, candidates)
    found_acronyms: Dict[str, List[str]] = {}
    not_acronyms: List[str] = []
    for word, expansions in llm_expansions.items():
        if expansions:
            found_acronyms[word] = expansions
        else:
            not_acronyms.append(word)

    try:
        saved_acronyms = save_llm_acronyms(found_acronyms)
    except Exception as e:
        # Postgres failed: still use the answer in this search; a later search asks again.
        logger.warning(f"[ACRONYM_LLM] saving LLM acronyms failed, used in this search only: {e}")
        saved_acronyms = list(found_acronyms)

    # A word that already had a row was turned off by an admin (detection would have found
    # an active or pending row), so it is not used and the LLM is not asked about it again.
    turned_off = [word for word in found_acronyms if word not in saved_acronyms]
    for word in turned_off:
        logger.info(f"[ACRONYM_LLM] not used {word!r}: already in the registry and turned off")
        del found_acronyms[word]
    remember_llm_rejected(not_acronyms + turned_off)

    detected.update(found_acronyms)
    return detected


def ask_llm_for_expansions(query: str, candidates: List[str]) -> Dict[str, List[str]]:
    """Return {word: full forms} for the candidates the LLM answered; [] means not an acronym.

    A candidate missing from the answer is missing here too. Returns {} on any failure or over the call limit.
    """
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT.format(max_expansions=settings.ACRONYM_LLM_MAX_EXPANSIONS)},
        {"role": "user", "content": USER_MESSAGE_TEMPLATE.format(query=query, candidates=", ".join(candidates))},
    ]

    if not _is_within_llm_call_limit():
        return {}

    logger.info(f"[ACRONYM_LLM] asking the AI service about {candidates}")
    try:
        response = ai_service_client.chat(
            messages, [ACRONYM_LLM_TOOL], ACRONYM_LLM_TOOL_CHOICE, settings.ACRONYM_LLM_TIMEOUT_SECONDS
        )
    except ai_service_client.AIServiceError as e:
        logger.warning(f"[ACRONYM_LLM] AI service call failed, search goes on without it: {e}")
        return {}

    try:
        arguments = _read_tool_arguments(response)
        if arguments is None:
            logger.warning(f"[ACRONYM_LLM] AI service answer is empty or not valid JSON: {str(response)[:500]}")
            return {}
        llm_expansions = _clean_llm_results(arguments, candidates)
    except (AttributeError, TypeError, KeyError, IndexError) as e:
        # An answer with an unexpected shape (e.g. "choices": [null]) must not fail the search.
        logger.warning(f"[ACRONYM_LLM] AI service answer has an unexpected shape, search goes on without it: {e}")
        return {}
    logger.info(f"[ACRONYM_LLM] answer: {llm_expansions}")
    return llm_expansions


def _read_tool_arguments(response: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The arguments of the tool call as a dict, or None if the answer has none.

    Some providers put the JSON in the message text instead of a tool call; that is read too.
    """
    choices = response.get("choices") or [{}]
    message = choices[0].get("message") or {}

    raw_arguments = None
    tool_calls = message.get("tool_calls") or []
    for tool_call in tool_calls:
        function = tool_call.get("function") or {}
        if function.get("name") == const.ACRONYM_LLM_TOOL_NAME:
            raw_arguments = function.get("arguments")
    if not raw_arguments:
        raw_arguments = message.get("content")
    if not raw_arguments or not isinstance(raw_arguments, str):
        return None

    try:
        arguments = json.loads(raw_arguments)
    except ValueError:
        return None
    if not isinstance(arguments, dict):
        return None
    return arguments


def _clean_llm_results(arguments: Dict[str, Any], candidates: List[str]) -> Dict[str, List[str]]:
    """Keep only answers for words we asked about; trim, dedupe and cap their full forms.

    [] only for a clear is_acronym=false. A broken answer, or a "yes" with no usable full
    form, is left out, so it is not negative-cached and a later search asks again.
    """
    results = arguments.get("results")
    if not isinstance(results, list):
        logger.warning(f"[ACRONYM_LLM] answer has no results list: {str(arguments)[:500]}")
        return {}

    llm_expansions: Dict[str, List[str]] = {}
    for result in results:
        if not isinstance(result, dict):
            continue
        word = str(result.get("word") or "").strip().upper()
        if word not in candidates:
            logger.info(f"[ACRONYM_LLM] ignored answer for {word!r}: not a candidate")
            continue
        if word in llm_expansions:
            logger.info(f"[ACRONYM_LLM] ignored answer for {word!r}: second answer for the same word")
            continue

        is_acronym = result.get("is_acronym")
        if is_acronym is False:
            llm_expansions[word] = []
            continue
        if is_acronym is not True:
            logger.info(f"[ACRONYM_LLM] ignored answer for {word!r}: is_acronym is not true or false")
            continue

        expansions: List[str] = []
        raw_expansions = result.get("expansions")
        if isinstance(raw_expansions, list):
            seen = set()
            for raw_expansion in raw_expansions:
                if not isinstance(raw_expansion, str):
                    continue
                expansion = " ".join(raw_expansion.split())
                is_unusable = not expansion or expansion.upper() == word or expansion.lower() in seen
                if is_unusable:
                    continue
                seen.add(expansion.lower())
                expansions.append(expansion)
        if not expansions:
            logger.info(f"[ACRONYM_LLM] ignored answer for {word!r}: no usable full form")
            continue
        llm_expansions[word] = expansions[:settings.ACRONYM_LLM_MAX_EXPANSIONS]
    return llm_expansions


def _is_within_llm_call_limit() -> bool:
    """True if the AI service may be called now; False after ACRONYM_LLM_MAX_CALLS_PER_MINUTE calls.

    All workers share one Redis counter. Redis deletes it 60 s after the first call, so the
    count starts again. If Redis fails, returns False: without the count, calls cannot be limited.
    """
    try:
        call_count = cache_client.increment(
            const.ACRONYM_LLM_CALL_COUNT_KEY, const.ACRONYM_LLM_CALL_COUNT_WINDOW_SECONDS
        )
    except Exception as e:
        logger.warning(f"[ACRONYM_LLM] AI call counter failed, skipping the LLM fallback for this query: {e}")
        return False

    max_calls = settings.ACRONYM_LLM_MAX_CALLS_PER_MINUTE
    if call_count > max_calls:
        logger.warning(f"[ACRONYM_LLM] more than {max_calls} AI calls in this minute; search goes on without the LLM")
        return False
    return True
