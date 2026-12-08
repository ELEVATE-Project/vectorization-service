"""Generic shared helpers used across services."""
from typing import Any, List, Optional
from urllib.parse import urlparse


def join_single_letter_runs(words: List[str]) -> List[str]:
    """Join each run of 2 or more one-letter words into one uppercase word.

    ["d", "i", "e", "t", "office"] -> ["DIET"]. Commons turns "D.I.E.T." into "d i e t",
    so acronym detection and LLM candidates also try the letters joined.
    """
    joined_words = []
    run_start = 0
    while run_start < len(words):
        if len(words[run_start]) != 1:
            run_start += 1
            continue
        run_end = run_start + 1
        while run_end < len(words) and len(words[run_end]) == 1:
            run_end += 1
        if run_end - run_start >= 2:
            joined_words.append("".join(words[run_start:run_end]).upper())
        run_start = run_end
    return joined_words


def normalize_theme(value: Optional[Any]) -> Optional[str]:
    """Strip leading and trailing whitespace only; None for a missing or blank value"""
    if value is None:
        return None
    # A theme is a unique code from Commons, so inner spacing and case are kept
    # exactly as sent; upload and search filters must see the same string.
    stripped = str(value).strip()
    return stripped or None


def is_http_url(url: Optional[str]) -> bool:
    """True for an absolute http or https URL with a host."""
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        # e.g. an unclosed IPv6 bracket: "http://[::1"
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)
