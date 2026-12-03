from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
import time
import jwt
from pydantic import BaseModel, Field, model_validator
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from backend.app.core.security import JWT_SECRET, JWT_ALGORITHM
from backend.app.services.database_export import database_file_response

from backend.app.core.deps import get_current_user
from backend.app.schemas.payloads import FullImportRequest, NotificationTestRequest, PromptDeleteRequest, PromptSaveRequest, SaveConfigRequest
from backend.app.services.config_service import (
    BLOCKED_PROMPT_FILES,
    delete_config_payload,
    delete_prompt_payload,
    export_config_payload,
    full_export_payload,
    full_import_payload,
    get_config_dependencies_payload,
    get_raw_config_payload,
    list_prompts_payload,
    read_prompt_payload,
    save_config_payload,
    save_prompt_payload,
    update_config_symbols_payload,
)
from backend.app.services.market_catalog_service import MarketCatalogUnavailable, list_market_symbols_payload
from backend.app.schemas.provider_models import (
    ProviderDiscoveryRequest,
    ProviderDiscoveryResponse,
    ProviderTestRequest,
    ProviderTestResponse,
)
from backend.app.services.provider_model_service import discover_provider_models, test_provider_model
from backend.utils.provider_catalog import CatalogError


router = APIRouter(prefix="/api/config", tags=["config"])
from backend.utils.exit_policy import ExitModeConflict
from backend.utils.spot_config_guard import SpotConfigConflict


class DiscoveryRoute(APIRoute):
    """Keep Pydantic's input echo out of this credential-bearing endpoint only."""
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe_handler(request: Request):
            try:
                response = await handler(request)
            except RequestValidationError:
                response = JSONResponse(status_code=422, content={"detail": {
                    "code": "invalid_request", "message": "Invalid model discovery request.", "retryable": False,
                }})
            except HTTPException as exc:
                response = JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers)
            response.headers["Cache-Control"] = "no-store"
            return response

        return safe_handler


discovery_router = APIRouter(route_class=DiscoveryRoute)


@discovery_router.post("/provider-models/discover", response_model=ProviderDiscoveryResponse)
async def discover_models(payload: ProviderDiscoveryRequest, _: dict = Depends(get_current_user)):
    try:
        return await discover_provider_models(payload)
    except CatalogError as exc:
        raise HTTPException(exc.status, exc.detail) from None


@discovery_router.post("/provider-models/test", response_model=ProviderTestResponse)
async def test_model(payload: ProviderTestRequest, _: dict = Depends(get_current_user)):
    try:
        return await test_provider_model(payload)
    except CatalogError as exc:
        raise HTTPException(exc.status, exc.detail) from None


router.include_router(discovery_router)


def validate_prompt_name(name: str) -> None:
    if (not name or name in {".", ".."} or ".." in name
            or any(char in name for char in ('/', '\\', ':', '\x00'))
            or not name.endswith('.txt')):
        raise HTTPException(400, "Invalid prompt filename")


@router.get("/market-symbols")
def market_symbols(
    exchange_profile_id: str | None = Query(None, max_length=200),
    exchange: str | None = Query(None, max_length=30),
    market_type: str = Query("spot", pattern="^(spot|swap)$"),
    keyword: str = Query("", max_length=100),
    quote: str = Query("", max_length=30),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
    symbols: str = Query("", max_length=1000),
    linear_only: bool = Query(False),
    _: dict = Depends(get_current_user),
):
    try:
        return {"success": True, **list_market_symbols_payload(
            exchange_profile_id, market_type, keyword, exchange=exchange,
            quote=quote, limit=limit, offset=offset, symbols=symbols.split(","),
            require_profile_market=True,
            linear_only=linear_only,
        )}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except MarketCatalogUnavailable as exc:
        raise HTTPException(502, str(exc)) from exc


class ConfigSymbolsRequest(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=10)
    expected_symbols: list[str] | None = Field(None, min_length=1, max_length=10)


class SchedulePreviewRequest(BaseModel):
    config: dict


class SpotCostBasisRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=100)
    quantity: float = Field(ge=0, allow_inf_nan=False)
    avg_cost: float = Field(ge=0, allow_inf_nan=False)

    @model_validator(mode='after')
    def require_cost_for_holdings(self):
        if self.quantity > 0 and self.avg_cost <= 0:
            raise ValueError('持仓数量大于零时，平均成本价必须大于零。')
        return self


@router.patch('/{config_id}/spot-cost-basis')
def update_spot_cost_basis(config_id: str, payload: SpotCostBasisRequest,
                           _: dict = Depends(get_current_user)):
    from backend.app.services.spot_cost_basis_service import (
        SpotCostBasisUnavailable, update_spot_cost_basis as update_basis,
    )
    try:
        basis = update_basis(config_id, payload.symbol, payload.quantity, payload.avg_cost)
        return {'success': True, 'cost_basis': basis}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except SpotConfigConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except SpotCostBasisUnavailable as exc:
        raise HTTPException(502, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post('/schedule-preview')
def preview_schedule(payload: SchedulePreviewRequest, _: dict = Depends(get_current_user)):
    from backend.utils.run_schedule import preview_dca_schedule
    try:
        return {'success': True, 'next_runs': preview_dca_schedule(payload.config, count=3)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.patch("/{config_id}/symbols")
def update_config_symbols(config_id: str, payload: ConfigSymbolsRequest, _: dict = Depends(get_current_user)):
    try:
        return {"success": True, **update_config_symbols_payload(
            config_id, payload.symbols, expected_symbols=payload.expected_symbols,
        )}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ExitModeConflict, SpotConfigConflict) as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except MarketCatalogUnavailable as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/polymarket/test")
def test_polymarket(payload: dict, _: dict = Depends(get_current_user)):
    from backend.utils.polymarket import event_slug, fetch_event

    try:
        slug = event_slug(str(payload.get("event", "")))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        from datetime import datetime, timezone

        return {"success": True, "event": {**fetch_event(slug)[0], "fetched_at": datetime.now(timezone.utc).isoformat()}}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Polymarket connection failed: {exc}") from exc


@router.post("/notifications/test")
def test_notifications(payload: NotificationTestRequest, _: dict = Depends(get_current_user)):
    from backend.utils.notifications import send_test_notification

    raw_secrets = None
    if payload.secrets:
        raw_secrets = {
            k: (v.model_dump() if hasattr(v, "model_dump") else v)
            for k, v in payload.secrets.items()
        }
    return send_test_notification(
        channel=payload.channel,
        draft_notifications=payload.notifications.model_dump() if payload.notifications else None,
        draft_secrets=raw_secrets,
    )


@router.get("")
def get_config(response: Response, _: dict = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    return {"success": True, **get_raw_config_payload()}


@router.put("")
def save_config(payload: SaveConfigRequest, _: dict = Depends(get_current_user)):
    try:
        return {
            "success": True,
            **save_config_payload(
                payload.globals.model_dump(mode="json"),
                [item.model_dump(mode="json", exclude_none=True) for item in payload.agents],
                [item.model_dump(mode="json", exclude_none=True) for item in payload.llm_providers],
                [item.model_dump(mode="json", exclude_none=True) for item in payload.exchange_profiles],
            ),
        }
    except (ExitModeConflict, SpotConfigConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketCatalogUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/export")
def export_config(_: dict = Depends(get_current_user)):
    content, filename = export_config_payload()
    headers = {"Content-Disposition": f'attachment; filename="{filename}"', 'Cache-Control': 'no-store'}
    return Response(content=content, media_type="application/json", headers=headers)


@router.get("/full-export")
def full_export(include_secrets: bool = Query(default=True), _: dict = Depends(get_current_user)):
    content, filename = full_export_payload(include_secrets=include_secrets)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"', 'Cache-Control': 'no-store'}
    return Response(content=content, media_type="application/json", headers=headers)


@router.get("/database/export")
def export_database(_: dict = Depends(get_current_user)):
    return database_file_response()


@router.post("/database/download-ticket")
def database_download_ticket(request: Request, user: dict = Depends(get_current_user)):
    # A short-lived, download-only cookie lets the browser stream straight to disk.
    # Audience isolation prevents this ticket from authorizing other API routes.
    token = jwt.encode({"sub": user["sub"], "aud": "database-download",
                        "exp": int(time.time()) + 120}, JWT_SECRET, algorithm=JWT_ALGORITHM)
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.set_cookie("db_download", token, max_age=120, httponly=True,
                        secure=request.url.scheme == "https", samesite="strict",
                        path="/api/config/database/download")
    return response


@router.get("/database/download")
def download_database(request: Request):
    try:
        jwt.decode(request.cookies.get("db_download", ""), JWT_SECRET,
                   algorithms=[JWT_ALGORITHM], audience="database-download",
                   options={"require": ["exp", "sub", "aud"]})
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "Download expired; request a new export") from exc
    return database_file_response()



@router.post("/full-import")
def full_import(payload: FullImportRequest, _: dict = Depends(get_current_user)):
    try:
        result = full_import_payload(data=dict(payload.data), write_env=payload.write_env)
    except (ExitModeConflict, SpotConfigConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketCatalogUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Import failed: {exc}") from exc
    return {"success": True, **result}


@router.get("/prompts")
def list_prompts(_: dict = Depends(get_current_user)):
    return {"success": True, **list_prompts_payload()}


@router.get("/prompts/content")
def read_prompt(name: str = Query(...), _: dict = Depends(get_current_user)):
    validate_prompt_name(name)
    if not name or ".." in name:
        raise HTTPException(status_code=400, detail="Invalid filename")
    if name in BLOCKED_PROMPT_FILES:
        raise HTTPException(status_code=403, detail="Prompt is blocked")
    return {"success": True, **read_prompt_payload(name)}


@router.put("/prompts")
def save_prompt(payload: PromptSaveRequest, _: dict = Depends(get_current_user)):
    validate_prompt_name(payload.name)
    if not payload.name or ".." in payload.name or not payload.name.endswith(".txt"):
        raise HTTPException(status_code=400, detail="Invalid prompt filename")
    if payload.name in BLOCKED_PROMPT_FILES:
        raise HTTPException(status_code=403, detail="Prompt is blocked")
    return {"success": True, **save_prompt_payload(payload.name, payload.content)}


@router.delete("/prompts")
def delete_prompt(payload: PromptDeleteRequest, _: dict = Depends(get_current_user)):
    validate_prompt_name(payload.name)
    if payload.name in BLOCKED_PROMPT_FILES:
        raise HTTPException(status_code=403, detail="Prompt is blocked")
    if not payload.name or payload.name in ["real.txt", "strategy.txt"]:
        raise HTTPException(status_code=400, detail="Protected prompt file")
    try:
        return {"success": True, **delete_prompt_payload(payload.name)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{config_id}/dependencies")
def config_dependencies(config_id: str, _: dict = Depends(get_current_user)):
    try:
        payload = get_config_dependencies_payload(config_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"success": True, **payload}


@router.delete("/{config_id}")
def delete_config(config_id: str, _: dict = Depends(get_current_user)):
    try:
        payload = delete_config_payload(config_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SpotConfigConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"success": True, **payload}
