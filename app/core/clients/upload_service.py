"""Indexing status callbacks to the upload service (Commons backend): POST {callback_url}.

Only a background run (POST /documents with a callback_url) reports its status. The callback
carries INTERNAL_API_TOKEN in the internal-access-token header, so no secret is sent in the
request. Commons sets only QUEUED, when the file is saved; this service sends:

    PROCESSING the background job has started
    COMPLETED  every chunk is stored
    FAILED     the job stopped; failed_stage says where (PROCESSING or EMBEDDING), reason says why

Body, as JSON:
    {"media_id": 123, "status": "FAILED", "run_ref": "...",
     "failed_stage": "EMBEDDING", "reason": "..."}

run_ref is sent back only when Commons sent one; failed_stage and reason only with FAILED.
The reason is for logs and support, never for end users.
"""
import asyncio
import logging
from typing import Optional

import httpx

from app.config import settings
from app.constants import constants as const
from app.validations.generic import to_media_id

logger = logging.getLogger(__name__)


async def send_status_callback(url: str, body: dict) -> bool:
    """POST one status to the upload service at url; True once it answered 2xx.

    Network errors and timeouts (httpx.RequestError) and 5xx answers are retried; a 4xx is
    not, because the same message would be refused again. None of these raise: nobody waits
    for the background job, so an undelivered callback is logged and the job ends. Any other
    exception is a bug and is raised.
    """
    attempts = const.COMMONS_CALLBACK_ATTEMPTS
    label = f"{body.get('status')} for media_id={body.get('media_id')} (run_ref={body.get('run_ref')})"
    headers = {const.COMMONS_CALLBACK_TOKEN_HEADER: settings.INTERNAL_API_TOKEN}

    async with httpx.AsyncClient(timeout=const.COMMONS_CALLBACK_TIMEOUT_SECONDS) as client:
        for attempt in range(1, attempts + 1):
            try:
                response = await client.post(url, json=body, headers=headers)
            except httpx.RequestError as exc:
                # Timeouts, refused or dropped connections, DNS failures
                problem = f"{type(exc).__name__}: {exc}"
            else:
                if response.is_success:
                    logger.info(f"Callback {label} delivered: {response.status_code} {response.text[:300]}")
                    return True
                if response.status_code < 500:
                    logger.error(
                        f"Callback {label} refused by the upload service: "
                        f"{response.status_code} {response.text[:300]}"
                    )
                    return False
                problem = f"HTTP {response.status_code}"

            logger.warning(f"Callback {label} attempt {attempt}/{attempts} failed: {problem}")
            if attempt < attempts:
                await asyncio.sleep(const.COMMONS_CALLBACK_FIRST_RETRY_WAIT_SECONDS * 2 ** (attempt - 1))

    logger.error(f"Callback {label} not delivered after {attempts} attempts")
    return False


class IndexingStatusReporter:
    """Reports the status of one background upload and remembers the stage it is in.

    The stage starts at PROCESSING (request checks, reading the file) and moves
    to EMBEDDING once the chunks are ready, so a FAILED callback can say where it stopped.
    """

    def __init__(self, source_id: str, run_ref: Optional[str], callback_url: str):
        self.media_id = to_media_id(source_id)
        self.run_ref = run_ref
        self.callback_url = callback_url
        self.stage = const.INDEXING_STAGE_PROCESSING

    async def _send(self, body: dict) -> None:
        await send_status_callback(self.callback_url, body)

    def _body(self, status: str, **extra) -> dict:
        body = {"media_id": self.media_id, "status": status}
        if self.run_ref:
            body["run_ref"] = self.run_ref
        body.update(extra)
        return body

    def enter_stage(self, stage: str) -> None:
        """Move to the next stage; nothing is sent, a later FAILED names it."""
        self.stage = stage

    async def started(self) -> None:
        await self._send(self._body(const.INDEXING_STATUS_PROCESSING))

    async def completed(self) -> None:
        await self._send(self._body(const.INDEXING_STATUS_COMPLETED))

    async def failed(self, reason) -> None:
        reason = str(reason)
        # The full reason goes to this service's log; the upload service gets it capped
        logger.error(
            f"Indexing failed for media_id={self.media_id} (run_ref={self.run_ref}) "
            f"at stage {self.stage}: {reason}"
        )
        await self._send(self._body(
            const.INDEXING_STATUS_FAILED,
            failed_stage=self.stage,
            reason=reason[:const.COMMONS_CALLBACK_REASON_MAX_CHARS],
        ))
