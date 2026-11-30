from datetime import datetime, timezone
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from backend.app.core.deps import get_current_user
from backend.app.schemas.decision_memory import RetryDecisionMemoryRequest
from backend.app.schemas.position_history import (
    ManualPositionCreateRequest,
    PositionDetailResponse,
    PositionOverrideRequest,
    PositionPage,
)
from backend.app.services.decision_memory_service import projection_status, retry_failed_projections
from backend.app.schemas.payloads import (
    CleanHistoryRequest,
    DeleteDailySummaryRequest,
    DeleteShortMemoriesRequest,
    GenerateDailySummaryRequest,
    GenerateShortMemoryRequest,
    UpdateShortMemoryRequest,
    UpdateDailySummaryRequest,
    ShortMemoryKey,
)
from backend.app.services.dashboard_service import (
    build_history_payload,
    clean_history_payload,
    generate_short_memory_payload,
    get_daily_summaries_payload,
    get_short_memories_payload,
    list_short_memories_payload,
    get_orders_payload,
    export_daily_summaries_payload,
    list_daily_summaries_payload,
    delete_daily_summary_payload,
    delete_short_memories_payload,
    update_daily_summary_payload,
    update_short_memory_payload,
    clear_short_memory_snapshot_payload,
)


router = APIRouter(prefix="/api/history", tags=["history"])


@router.get('/positions', response_model=PositionPage)
def positions_history(config_id: str, symbol: str | None = None,
                      status: Literal['open', 'closed', 'unconfirmed'] | None = None,
                      page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
                      _: dict = Depends(get_current_user)):
    from backend.app.services.position_history_service import position_page
    try:
        return position_page(config_id, symbol=symbol, status=status, page=page, per_page=per_page)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get('/positions/{position_id}', response_model=PositionDetailResponse)
def position_history_detail(position_id: str, config_id: str, _: dict = Depends(get_current_user)):
    from backend.app.services.position_history_service import position_detail
    try:
        return position_detail(config_id, position_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post('/positions', response_model=PositionDetailResponse)
def create_manual_position_history(payload: ManualPositionCreateRequest, _: dict = Depends(get_current_user)):
    from backend.app.services.position_history_service import create_manual_position
    try:
        return create_manual_position(payload.config_id, payload.model_dump(exclude={'config_id'}))
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.put('/positions/{position_id}')
def update_position_history_override(position_id: str, payload: PositionOverrideRequest, _: dict = Depends(get_current_user)):
    from backend.app.services.position_history_service import save_position_override
    try:
        return save_position_override(payload.config_id, position_id, payload.model_dump(exclude={'config_id'}))
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete('/positions/{position_id}')
def delete_position_history_override(position_id: str, config_id: str, _: dict = Depends(get_current_user)):
    from backend.app.services.position_history_service import remove_position_override
    try:
        return remove_position_override(config_id, position_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post('/positions/{position_id}/claim-fills')
def claim_position_unattributed_fills(position_id: str, config_id: str, _: dict = Depends(get_current_user)):
    from backend.app.services.position_history_service import claim_unattributed_position_fills
    try:
        return claim_unattributed_position_fills(config_id, position_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/trade-calls')
def trade_calls(config_id: str, page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
                action: str | None = None, status: str | None = None,
                start: datetime | None = None, end: datetime | None = None, _: dict = Depends(get_current_user)):
    from backend.config import config
    from backend.database.trade_calls import list_trade_calls
    if not config.get_config_by_id(config_id):
        raise HTTPException(404, 'Config not found')
    if any(value is not None and value.tzinfo is None for value in (start, end)):
        raise HTTPException(422, 'Filter timestamps must include a timezone')
    if start and end and start > end:
        raise HTTPException(422, 'Start must not be later than end')
    return {'success': True, **list_trade_calls(config_id, page=page, per_page=per_page,
        action=action, status=status,
        start=start.astimezone(timezone.utc).isoformat(timespec='microseconds') if start else None,
        end=end.astimezone(timezone.utc).isoformat(timespec='microseconds') if end else None)}


@router.get('/position-cycles')
def position_cycles_history(config_id: str, _: dict = Depends(get_current_user)):
    from backend.config import config
    from backend import database
    from backend.utils.execution_ledger import recent_activity_data, closed_positions_from_activity
    cfg = config.get_config_by_id(config_id)
    if not cfg:
        raise HTTPException(404, 'Config not found')
    activity = recent_activity_data(config_id, cfg.get('symbol', '')) if cfg.get('mode') == 'REAL' else None
    rows = (closed_positions_from_activity(activity) if activity is not None else
            database.get_closed_positions_7d(config_id, cfg.get('symbol'), mode=cfg.get('mode')))
    return {'positions': rows, 'summary': database.format_closed_positions_summary(rows),
            'activity': activity if activity is not None else ''}


@router.get("")
def history(symbol: str = "BTC/USDT", config_id: str = "ALL", page: int = 1, compare_ids: str = "", _: dict = Depends(get_current_user)):
    compare = [item.strip() for item in compare_ids.split(",") if item.strip()]
    payload = build_history_payload(symbol=symbol, agent_filter=config_id, page=page, compare_ids=compare)
    return {"success": True, **payload}


@router.get("/orders")
def orders(config_id: str, page: int = 1, per_page: int = 20, _: dict = Depends(get_current_user)):
    return {"success": True, **get_orders_payload(config_id, page, per_page)}


@router.get("/daily-summaries")
def daily_summaries(
    config_id: str = "ALL",
    symbol: str | None = None,
    days: int | None = 7,
    limit: int = 200,
    _: dict = Depends(get_current_user),
):
    if config_id and config_id != "ALL" and not symbol:
        return {"success": True, **get_daily_summaries_payload(config_id, days or 7)}
    return {
        "success": True,
        **list_daily_summaries_payload(symbol=symbol, config_id=config_id, days=days, limit=limit),
    }


@router.get("/daily-summaries/export")
def export_daily_summaries(
    config_id: str = "ALL",
    symbol: str | None = None,
    days: int | None = None,
    _: dict = Depends(get_current_user),
):
    content = export_daily_summaries_payload(symbol=symbol, config_id=config_id, days=days)
    return Response(
        content=content,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="daily_summaries.txt"'},
    )


@router.post("/daily-summaries/generate")
def generate_daily_summary(payload: GenerateDailySummaryRequest, _: dict = Depends(get_current_user)):
    raise HTTPException(410, "Daily memory has been retired; use rolling short memory")


@router.get("/short-memories")
def short_memories(
    config_id: str = "ALL",
    symbol: str | None = None,
    limit: int = 200,
    _: dict = Depends(get_current_user),
):
    if config_id and config_id != "ALL" and not symbol:
        return {"success": True, **get_short_memories_payload(config_id, limit=limit)}
    return {"success": True, **list_short_memories_payload(symbol=symbol, config_id=config_id, limit=limit)}


@router.post("/short-memories/generate")
def generate_short_memory(payload: GenerateShortMemoryRequest, _: dict = Depends(get_current_user)):
    try:
        return {"success": True, **generate_short_memory_payload(payload.config_id, payload.bucket_start)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get('/short-memories/{memory_id}/details')
def short_memory_details(memory_id: int, _: dict = Depends(get_current_user)):
    from backend.app.services.memory_view_service import memory_audit_detail
    try:
        return {'success': True, **memory_audit_detail(memory_id)}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get('/short-memories/projections/status')
def short_memory_projection_status(config_id: str, _: dict = Depends(get_current_user)):
    try:
        return {'success': True, **projection_status(config_id)}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post('/short-memories/projections/retry')
def retry_short_memory_projections(payload: RetryDecisionMemoryRequest, _: dict = Depends(get_current_user)):
    try:
        return {'success': True, **retry_failed_projections(payload.config_id)}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.put("/short-memories")
def update_short_memory(payload: UpdateShortMemoryRequest, _: dict = Depends(get_current_user)):
    try:
        return {
            "success": True,
            **update_short_memory_payload(
                payload.config_id,
                payload.bucket_start,
                payload.market_summary,
                payload.position_summary,
            ),
        }
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete('/short-memories/execution-snapshot')
def clear_short_memory_snapshot(payload: ShortMemoryKey, _: dict = Depends(get_current_user)):
    try:
        return {'success': True, **clear_short_memory_snapshot_payload(payload.config_id, payload.bucket_start)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/short-memories")
def delete_short_memories(payload: DeleteShortMemoriesRequest, _: dict = Depends(get_current_user)):
    buckets = [item.model_dump() for item in payload.buckets]
    has_filter = any(
        [
            payload.symbol,
            payload.config_id and payload.config_id != "ALL",
            payload.bucket_start_from,
            payload.bucket_start_to,
            buckets,
        ]
    )
    if not has_filter:
        raise HTTPException(status_code=400, detail="At least one delete filter is required")
    try:
        return {
            "success": True,
            **delete_short_memories_payload(
                symbol=payload.symbol,
                config_id=payload.config_id,
                bucket_start_from=payload.bucket_start_from,
                bucket_start_to=payload.bucket_start_to,
                buckets=buckets,
            ),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/daily-summaries")
def update_daily_summary(payload: UpdateDailySummaryRequest, _: dict = Depends(get_current_user)):
    return {"success": True, **update_daily_summary_payload(payload.date, payload.config_id, payload.summary)}


@router.delete("/daily-summaries")
def delete_daily_summary(payload: DeleteDailySummaryRequest, _: dict = Depends(get_current_user)):
    try:
        return {"success": True, **delete_daily_summary_payload(payload.date, payload.config_id)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/clean")
def clean_history(payload: CleanHistoryRequest, _: dict = Depends(get_current_user)):
    return {"success": True, **clean_history_payload(payload.symbol)}
