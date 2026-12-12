from backend.config import config as global_config
from backend.utils.spot_portfolio import get_config_symbols, SPOT_MARKET_TIMEFRAMES

from backend.app.services.dashboard_service import (
    build_dashboard_overview,
    get_dashboard_data,
    build_history_payload,
    get_short_memories_payload,
    list_short_memories_payload,
    get_recent_order_activity_payload,
    list_daily_summaries_payload,
)
from backend.app.services.stats_service import (
    get_equity_compare_payload,
    get_kline_payload,
    get_position_stats_payload,
    get_token_stats_payload,
)


def _resolved_market_timeframes(config_payload: dict | None = None) -> list[str]:
    timeframes = [str(item).strip() for item in list((config_payload or {}).get("market_timeframes") or []) if str(item).strip()]
    if timeframes:
        return timeframes
    if str((config_payload or {}).get('mode') or '').upper() == 'SPOT_DCA':
        return list(SPOT_MARKET_TIMEFRAMES)
    if (config_payload or {}).get('market_profile') == 'hourly':
        return ['1h', '4h', '1d']
    return [str(item).strip() for item in list(getattr(global_config, "market_timeframes", None) or ["15m", "1h", "4h", "1d", "1w"]) if str(item).strip()]


def _usage_summary(payload: dict) -> dict:
    daily = payload.get("daily", [])
    models = payload.get("models", [])
    agents = payload.get("agents", [])
    total_tokens = sum(int(item.get("total", 0) or 0) for item in daily)
    summary = payload.get("summary") or {}
    total_cost = summary.get("cost")
    latest_day = daily[0] if daily else None
    return {
        "total_tokens_14d": total_tokens,
        "total_cost": total_cost,
        "costs_by_currency": summary.get("costs_by_currency", {}),
        "unpriced_calls": summary.get("unpriced_calls", 0),
        "tracked_models": len(models),
        "tracked_agents": len(agents),
        "latest_day": latest_day,
    }


def build_public_dashboard_payload(symbol: str | None = None) -> dict:
    overview = build_dashboard_overview(symbol=symbol)
    from .dashboard_read_model import load_agent_metrics
    from backend import storage
    summaries = overview.get('agent_summaries', [])
    if summaries:
        visible = {item['config_id'] for item in summaries}
        configs = [cfg for cfg in global_config.get_all_symbol_configs() if cfg.get('config_id') in visible]
        with storage.get_connection() as conn:
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            metrics = load_agent_metrics(conn,configs,symbol,global_config)
        for item in summaries:
            item.update(metrics.get(item['config_id'],dict(latest_equity=None,return_pct=None,
                        position_summary=dict(status='unknown',count=None,positions=[],observed_at=None,unrealized_pnl=None))))
    usage = get_token_stats_payload()
    compare_candidates = [
        {
            "config_id": item.get("config_id"),
            "display_name": item.get("display_name"),
            "mode": item.get("mode"),
            "model": item.get("model"),
            "enabled": item.get("enabled"),
            "timestamp": item.get("timestamp"),
        }
        for item in overview.get("agent_summaries", [])
    ]
    return {
        **overview,
        "compare_candidates": compare_candidates,
        "default_compare_ids": [item["config_id"] for item in compare_candidates if item.get("config_id")],
        "usage_summary": _usage_summary(usage),
        "usage_today": usage.get("today", {}),
    }


def build_public_compare_payload(symbol: str | None, config_ids: str = "") -> dict:
    return get_equity_compare_payload(symbol, config_ids)


def build_public_history_payload(symbol: str, config_id: str = "ALL", page: int = 1, compare_ids: list[str] | None = None) -> dict:
    return build_history_payload(symbol=symbol, agent_filter=config_id, page=page, compare_ids=compare_ids or [])


def build_public_daily_summaries_payload(
    symbol: str | None = None,
    config_id: str | None = "ALL",
    days: int | None = 7,
    limit: int = 200,
) -> dict:
    return list_daily_summaries_payload(symbol=symbol, config_id=config_id, days=days, limit=limit)


def build_public_short_memories_payload(
    symbol: str | None = None,
    config_id: str | None = "ALL",
    limit: int = 200,
) -> dict:
    return list_short_memories_payload(symbol=symbol, config_id=config_id, limit=limit)


def build_public_workspace_payload(config_id: str, timeframe: str = "1h", symbol: str | None = None, section: str = 'all') -> dict:
    if section not in {'all', 'context', 'account', 'chart'}:
        raise ValueError('Unknown workspace section')
    selected_symbol = symbol
    cfg = global_config.get_config_by_id(config_id)
    if not cfg:
        raise FileNotFoundError(f"Config not found: {config_id}")
    if selected_symbol and selected_symbol not in get_config_symbols(cfg):
        raise ValueError(f'Symbol {selected_symbol} is not configured for {config_id}')

    payload = {'timeframe': timeframe, 'market_timeframes': _resolved_market_timeframes(cfg)}
    if section in {'account', 'all'}:
        payload['position'] = get_position_stats_payload(config_id)
    if section in {'chart', 'all'}:
        payload['kline'] = get_kline_payload(config_id, timeframe, symbol=selected_symbol) if selected_symbol else get_kline_payload(config_id, timeframe)
    if section != 'all' and section != 'context':
        return payload
    symbol = cfg.get("symbol")
    agents = get_dashboard_data(symbol, config_id=config_id)
    agent = agents[0] if agents else None
    if not agent:
        raise FileNotFoundError(f"Workspace not found: {config_id}")

    return {
        "timeframe": timeframe,
        "market_timeframes": _resolved_market_timeframes(cfg),
        "agent": agent,
        **payload,
        "orders": get_recent_order_activity_payload(config_id, limit=40),
        "short_memories": get_short_memories_payload(config_id, limit=1),
    }


def build_public_usage_payload() -> dict:
    payload = get_token_stats_payload()
    payload["summary"] = _usage_summary(payload)
    return payload
