"""Batch the per-task details needed by dashboard and public workspace views."""
from __future__ import annotations

from backend import storage


def load_recent_orders(connection, config_ids: list[str], limit: int = 10) -> dict:
    """Keep each task's newest orders and full count without borrowing more connections."""
    result = {config_id: {"orders": [], "total": 0} for config_id in config_ids}
    if not result:
        return result

    # LATERAL limits rows per task before returning them; a global LIMIT would
    # let a busy task consume the entire page for every other task. Counting
    # in the same statement keeps totals and rows on one snapshot while new
    # orders are being committed.
    for row in connection.execute(
        "SELECT recent.*, selected.order_total AS dashboard_order_total "
        "FROM (SELECT config_id, COUNT(*) AS order_total FROM orders "
        "WHERE config_id = ANY(%s) GROUP BY config_id) selected "
        "CROSS JOIN LATERAL (SELECT * FROM orders "
        "WHERE config_id = selected.config_id ORDER BY id DESC LIMIT %s) recent "
        "ORDER BY recent.config_id, recent.id DESC",
        (config_ids, limit),
    ):
        order = storage.record(row)
        result[row["config_id"]]["total"] = order.pop("dashboard_order_total")
        result[row["config_id"]]["orders"].append(order)
    return result


def load_memory_updates(connection, latest_summaries: dict) -> dict:
    """Read only the exact config/run pairs represented by the latest summaries."""
    pairs = [(config_id, row["run_id"]) for config_id, row in latest_summaries.items()
             if row.get("run_id")]
    if not pairs:
        return {}
    placeholders = ",".join(["(%s,%s)"] * len(pairs))
    rows = connection.execute(
        "SELECT config_id, run_id, status, attempts, error FROM memory_update_jobs "
        f"WHERE (config_id, run_id) IN ({placeholders})",
        tuple(value for pair in pairs for value in pair),
    )
    return {
        (row["config_id"], row["run_id"]): {
            key: row[key] for key in ("status", "attempts", "error")
        }
        for row in rows
    }


def load_agent_metrics(conn, configs, symbol=None, config_source=None):
    """Read all visible observations and daily comparison inputs in one snapshot."""
    from collections import defaultdict
    from backend.utils.spot_portfolio import get_config_symbols
    from backend.utils.real_returns import configured_scope, adjusted_points
    from .dashboard_observations import summary, finite
    from .stats_service import group_equity_configs, _equity_series_metadata
    from .spot_history_service import holding_points

    if not configs:
        return {}
    ids = [cfg['config_id'] for cfg in configs]
    records = {
        (row['config_id'], row['symbol']): row
        for row in conn.execute('SELECT * FROM dashboard_position_observations WHERE config_id=ANY(%s)', (ids,))
    }
    symbols = {
        cfg['config_id']: (
            [symbol] if symbol in get_config_symbols(cfg) else [] if symbol else get_config_symbols(cfg)
        )
        for cfg in configs
    }
    output = {
        cfg['config_id']: dict(
            latest_equity=None, return_pct=None, position_summary=summary(cfg, symbols[cfg['config_id']], records)
        )
        for cfg in configs
    }
    groups = group_equity_configs([cfg for cfg in configs if cfg.get('enabled', True)], symbol, config_source)
    points, spot, coverage, flows = (defaultdict(list) for _ in range(4))
    real, scopes, strategy, dca = {}, {}, {}, []
    for cfg in groups:
        cid = cfg['config_id']
        mode = cfg.get('mode', 'STRATEGY').upper()
        if mode == 'REAL':
            real.update({member: cid for member in cfg['_config_ids']})
            try:
                scopes[cid] = configured_scope(cid, config_source)
            except (ValueError, AttributeError, KeyError):
                pass
        elif mode == 'STRATEGY':
            strategy[cid] = symbol or cfg.get('symbol') or next(iter(symbols[cid]), '')
        elif mode == 'SPOT_DCA':
            dca.append(cid)
    if strategy:
        for row in conn.execute(
            """SELECT DISTINCT ON (config_id,substring(timestamp,1,10))
                config_id,substring(timestamp,1,10) AS day,coalesce(total_equity,balance) AS equity
                FROM mock_balance_history JOIN unnest(%s::text[],%s::text[]) AS target(config_id,symbol)
                USING(config_id,symbol) WHERE coalesce(total_equity,balance)>0
                ORDER BY config_id,substring(timestamp,1,10),id DESC""",
            (list(strategy), list(strategy.values())),
        ):
            points[row['config_id']].append(dict(date=row['day'], equity=row['equity']))
    if dca:
        for row in conn.execute(
            """SELECT d.config_id,d.snapshot_date,d.symbol,d.total_invested,d.remaining_cost,
                d.market_value,d.cost_basis_revision,b.updated_at AS calibrated_at
                FROM dca_daily_snapshots d LEFT JOIN spot_cost_basis_revisions b
                ON b.config_id=d.config_id AND b.symbol=d.symbol AND b.revision=d.cost_basis_revision
                WHERE d.config_id=ANY(%s) ORDER BY d.snapshot_date,d.symbol""",
            (dca,),
        ):
            if row['symbol'] in symbols[row['config_id']]:
                spot[row['config_id']].append(row)
        for cid in dca:
            points[cid] = holding_points(spot[cid], symbols[cid])
    if real:
        for row in conn.execute(
            """SELECT DISTINCT ON (leader,substring(timestamp,1,10))
            leader,timestamp,total_equity FROM balance_history JOIN unnest(%s::text[],%s::text[])
            AS target(config_id,leader) USING(config_id)
            WHERE (%s::text IS NULL OR symbol=%s) AND total_equity IS NOT NULL
            ORDER BY leader,substring(timestamp,1,10),timestamp DESC,id DESC""",
            (list(real), list(real.values()), symbol, symbol),
        ):
            points[row['leader']].append(
                dict(date=row['timestamp'][:10], timestamp=row['timestamp'], equity=row['total_equity'])
            )
        if scopes:
            for scope, start, end in conn.execute(
                'SELECT account_scope,start_ms,end_ms FROM real_cashflow_coverage WHERE account_scope=ANY(%s)',
                (list(scopes.values()),),
            ):
                coverage[scope].append((start, end))
            for row in conn.execute(
                "SELECT account_scope,timestamp_ms,amount FROM real_cashflows WHERE account_scope=ANY(%s) AND currency='USDT'",
                (list(scopes.values()),),
            ):
                flows[row['account_scope']].append(row)
        for cid in set(real.values()):
            scope = scopes.get(cid)
            points[cid] = adjusted_points(
                points[cid],
                flows[scope],
                coverage[scope],
                reason=None if scope else 'account_or_exchange_unavailable',
            )
    for cfg in groups:
        result = _equity_series_metadata(points[cfg['config_id']])
        for member in cfg['_config_ids']:
            output[member].update(
                latest_equity=finite(result['latest_equity']), return_pct=finite(result['return_pct'])
            )
    return output
