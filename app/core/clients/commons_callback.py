"""Indexing status callbacks to Commons (POST {callback_url}).

Only a background run (POST /documents with async_mode=true) reports its progress. Commons sends callback_url and callback_token with the file, and the
token goes back in the X-Callback-Token header of every callback. Commons has already set
QUEUED and PROCESSING; this service sends:

    EMBEDDING  the chunks are ready and are being embedded and written to Qdrant
    COMPLETED  every chunk is stored (and the old version removed)
    FAILED     the job stopped; failed_stage says where, reason says why

Body, as JSON:
    {"media_id": 123, "status": "FAILED", "run_ref": "...",
     "failed_stage": "EMBEDDING", "reason": "..."}

run_ref is sent back only when Commons sent one; failed_stage and reason only with FAILED.
The reason is for logs and support, never for end users.
"""
import asyncio
import logging
from typing import Optional, Union
from urllib.parse import urlparse

import httpx

from app.constants import constants as const

logger = logging.getLogger(__name__)


def is_valid_callback_url(url: str) -> bool:
    """True for an absolute http or https URL."""
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _media_id(source_id: str) -> Union[int, str]:
    """Commons uses the Media id as source_id; send it as a number when it is one."""
    source_id = (source_id or "").strip()
    return int(source_id) if source_id.isdigit() else source_id


async def send_status_callback(url: str, token: str, body: dict) -> bool:
    """POST one status to Commons at url. Never raises; True once Commons answered 2xx.

    Network errors and 5xx are retried (2 tries each for progress and COMPLETED/FAILED);
    a 4xx is not, because the same message would be refused again. Never raising
    matters: a lost COMPLETED must not turn the caller's success into a FAILED.
    """
    is_final = body.get("status") in const.INDEXING_FINAL_STATUSES
    attempts = const.COMMONS_CALLBACK_FINAL_ATTEMPTS if is_final else const.COMMONS_CALLBACK_PROGRESS_ATTEMPTS
    label = f"{body.get('status')} for media_id={body.get('media_id')} (run_ref={body.get('run_ref')})"
    headers = {const.COMMONS_CALLBACK_TOKEN_HEADER: token}

    try:
        async with httpx.AsyncClient(timeout=const.COMMONS_CALLBACK_TIMEOUT_SECONDS) as client:
            for attempt in range(1, attempts + 1):
                try:
                    response = await client.post(url, json=body, headers=headers)
                except Exception as exc:
                    problem = f"{type(exc).__name__}: {exc}"
                else:
                    if response.is_success:
                        logger.info(f"Callback {label} delivered: {response.status_code} {response.text[:300]}")
                        return True
                    if response.status_code < 500:
                        logger.error(
                            f"Callback {label} refused by Commons: {response.status_code} {response.text[:300]}"
                        )
                        return False
                    problem = f"HTTP {response.status_code}"

                logger.warning(f"Callback {label} attempt {attempt}/{attempts} failed: {problem}")
                if attempt < attempts:
                    await asyncio.sleep(const.COMMONS_CALLBACK_FIRST_RETRY_WAIT_SECONDS * 2 ** (attempt - 1))
    except Exception as exc:
        # still never raise to the job
        logger.error(f"Callback {label} could not be sent: {type(exc).__name__}: {exc}")
        return False

    logger.error(f"Callback {label} not delivered after {attempts} attempts")
    return False


class IndexingStatusReporter:
    """Reports one background upload to Commons and remembers the stage it is in.

    The stage starts at PROCESSING (request checks, reading the file) and moves
    to EMBEDDING once the chunks are ready, so a FAILED callback can say where it stopped.
    """

    def __init__(self, source_id: str, run_ref: Optional[str], callback_url: str, callback_token: str):
        self.media_id = _media_id(source_id)
        self.run_ref = run_ref
        self.callback_url = callback_url
        self.callback_token = callback_token
        self.stage = const.INDEXING_STATUS_PROCESSING

    async def _send(self, body: dict) -> None:
        await send_status_callback(self.callback_url, self.callback_token, body)

    def _body(self, status: str, **extra) -> dict:
        body = {"media_id": self.media_id, "status": status}
        if self.run_ref:
            body["run_ref"] = self.run_ref
        body.update(extra)
        return body

    async def progress(self, status: str) -> None:
        """Move to a new in-progress stage and tell Commons."""
        # Set first: even if Commons never hears about it, a later FAILED names the real stage
        self.stage = status
        await self._send(self._body(status))

    async def completed(self) -> None:
        await self._send(self._body(const.INDEXING_STATUS_COMPLETED))

    async def failed(self, reason) -> None:
        reason = str(reason)
        # The full reason goes to this service's log; Commons gets it capped
        logger.error(
            f"Indexing failed for media_id={self.media_id} (run_ref={self.run_ref}) "
            f"at stage {self.stage}: {reason}"
        )
        await self._send(self._body(
            const.INDEXING_STATUS_FAILED,
            failed_stage=self.stage,
            reason=reason[:const.COMMONS_CALLBACK_REASON_MAX_CHARS],
        ))
