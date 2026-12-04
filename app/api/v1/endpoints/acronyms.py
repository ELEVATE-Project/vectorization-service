import csv
import io
import logging
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.api.deps import verify_internal_token_if_enforced
from app.config import settings
from app.constants import constants as const
from app.constants import messages as msg
from app.models.api_models import (
    AcronymBulkUploadResponse,
    AcronymItem,
    AcronymListResponse,
    AcronymStatusChangeRequest,
    AcronymStatusChangeResponse,
)
from app.models.db_models import AcronymMapping
from app.services.acronym_candidates import remember_llm_rejected
from app.services.acronym_service import (
    AcronymNotFoundError,
    AcronymStatusChangeError,
    bulk_upsert,
    change_acronym_status,
    invalidate_cache,
    list_acronyms,
    load_acronym_cache,
)
from app.validations.acronym import AcronymCsvError, validate_csv_header, validate_csv_rows_present

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get(
    "",
    response_model=AcronymListResponse,
    dependencies=[Depends(verify_internal_token_if_enforced)],
)
async def get_acronyms(
    prefix: Optional[str] = Query(None, description="Case-insensitive match against the start of the acronym key"),
    is_active: Optional[bool] = Query(
        None, description="true: status active; false: pending, inactive or rejected; omit for all"
    ),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    status: Optional[str] = Query(None, description="active, pending, inactive or rejected; omit for all"),
):
    """List the acronym dictionary, active and inactive rows by default.

    Needs internal_access_token when INTERNAL_TOKEN_ENFORCED is true.
    """
    if status is not None and status not in const.ACRONYM_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=msg.ACRONYM_STATUS_INVALID.format(allowed=list(const.ACRONYM_STATUSES), status=status),
        )
    rows, total = await run_in_threadpool(
        list_acronyms, prefix=prefix, is_active=is_active, limit=limit, offset=offset, status=status
    )
    return AcronymListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[_to_acronym_item(row) for row in rows],
    )


@router.patch(
    "/{acronym}/status",
    response_model=AcronymStatusChangeResponse,
    dependencies=[Depends(verify_internal_token_if_enforced)],
)
async def change_status(acronym: str, request: AcronymStatusChangeRequest):
    """Change an acronym's status: approve, turn off (soft delete, the row stays) or turn back on.

    Allowed changes are in ACRONYM_STATUS_TRANSITIONS; an unknown status gets 400, a change that
    is not allowed 409, an unknown acronym 404. A database error is not caught; FastAPI returns 500.
    Needs internal_access_token when INTERNAL_TOKEN_ENFORCED is true.
    """
    new_status = request.status
    if new_status not in const.ACRONYM_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=msg.ACRONYM_STATUS_INVALID.format(allowed=list(const.ACRONYM_STATUSES), status=new_status),
        )

    try:
        row, previous_status = await run_in_threadpool(change_acronym_status, acronym, new_status)
    except AcronymNotFoundError as e:
        raise HTTPException(status_code=404, detail=msg.ACRONYM_NOT_FOUND.format(acronym=str(e))) from e
    except AcronymStatusChangeError as e:
        allowed_statuses = list(const.ACRONYM_STATUS_TRANSITIONS.get(e.current_status, ()))
        detail = msg.ACRONYM_STATUS_CHANGE_NOT_ALLOWED.format(
            acronym=e.acronym, status=e.current_status, new_status=new_status, allowed=allowed_statuses
        )
        raise HTTPException(status_code=409, detail=detail) from e
    logger.info(f"Acronym {row.acronym!r} status changed: {previous_status} -> {row.status}")

    cache_refreshed = await run_in_threadpool(invalidate_cache, [row.acronym])
    # Without this, the next search would ask the LLM about the word only to find it turned off.
    if row.status in const.ACRONYM_TURNED_OFF_STATUSES:
        await run_in_threadpool(remember_llm_rejected, [row.acronym])
    return AcronymStatusChangeResponse(
        previous_status=previous_status, cache_refreshed=cache_refreshed, item=_to_acronym_item(row)
    )


def _to_acronym_item(row: AcronymMapping) -> AcronymItem:
    return AcronymItem(
        acronym=row.acronym,
        expansions=row.expansions,
        description=row.description,
        is_active=row.status == const.STATUS_ACTIVE,
        status=row.status,
        source=row.source,
        created_by=row.created_by,
        updated_by=row.updated_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.post(
    "/bulkUpload",
    response_model=AcronymBulkUploadResponse,
    dependencies=[Depends(verify_internal_token_if_enforced)],
)
async def bulk_upload_acronyms(file: UploadFile = File(...)):
    """Upsert acronyms from a CSV: acronym, expansions (pipe-separated), description, is_active.

    Needs internal_access_token when INTERNAL_TOKEN_ENFORCED is true. Bad rows are reported
    in `errors`; the rest commit.
    """
    max_size_mb = settings.ACRONYM_BULK_UPLOAD_MAX_SIZE_MB
    max_bytes = max_size_mb * 1024 * 1024
    # One byte past the limit is enough to know it's too big, without pulling
    # an oversized upload into worker memory first.
    raw = await file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=msg.ACRONYM_CSV_TOO_LARGE.format(max_size_mb=max_size_mb),
        )

    try:
        # utf-8-sig drops an Excel/Sheets BOM, which would otherwise join the
        # first header name and fail every row.
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail=msg.ACRONYM_CSV_NOT_UTF8)

    reader = csv.DictReader(io.StringIO(text))
    try:
        reader.fieldnames = validate_csv_header(reader.fieldnames or [])
        rows = list(reader)
        validate_csv_rows_present(rows)
    except AcronymCsvError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # bulk_upsert/invalidate_cache/load_acronym_cache are all synchronous, blocking
    # Postgres/Redis I/O — run_in_threadpool keeps them off the event loop.
    try:
        created, updated, deactivated, errors = await run_in_threadpool(bulk_upsert, rows)
    except SQLAlchemyError as e:
        # A lost connection during commit can still have saved it; a retry is safe (upsert).
        logger.error(f"Acronym bulk upload failed in the database, outcome unconfirmed: {e}")
        raise HTTPException(
            status_code=503 if isinstance(e, OperationalError) else 500,
            detail=msg.ACRONYM_UPLOAD_DB_ERROR,
        ) from e

    # Committed already; delete the uploaded keys, then reload every active acronym.
    # Deactivated keys stay deleted, since the reload writes active ones only.
    # cache_refreshed=False means stale entries may be served. See design notes.
    cache_refreshed = True
    if created or updated:
        deleted = await run_in_threadpool(invalidate_cache, created + updated)
        reloaded = await run_in_threadpool(load_acronym_cache)
        cache_refreshed = deleted and reloaded

    if not cache_refreshed:
        logger.warning(
            "Acronym bulk upload committed but the cache could not be updated; "
            "stale entries may be served until their TTL expires"
        )

    logger.info(
        f"Acronym bulk upload: {len(created)} created, {len(updated)} updated, "
        f"{len(deactivated)} deactivated, {len(errors)} error(s)"
    )
    return AcronymBulkUploadResponse(
        received=len(rows),
        created=len(created),
        updated=len(updated),
        # Already computed by bulk_upsert and used above to invalidate the
        # right cache keys; it was simply never surfaced to the caller.
        deactivated=len(deactivated),
        cache_refreshed=cache_refreshed,
        errors=errors,
        created_acronyms=created,
        updated_acronyms=updated,
        deactivated_acronyms=deactivated,
    )
