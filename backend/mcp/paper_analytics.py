"""Paper trading call-volume telemetry and multi-dimensional analytics."""
from __future__ import annotations

from decimal import Decimal
import json
import logging
import time

from backend.storage import record
from . import paper, paper_statistics, store

logger = logging.getLogger('PaperAnalytics')


def record_call(
    namespace: str | None,
    principal: str | None,
    tool: str,
    status: str,
    *,
    user_id: str | None = None,
    duration_ms: float | None = None,
    error: str | None = None,
) -> None:
    """Best-effort insert into paper_tool_calls; telemetry must never fail trading."""
    if not namespace or not tool:
        return
    try:
        with store.connection(recovery=True) as conn:
            conn.execute(
                'INSERT INTO paper_tool_calls(timestamp,namespace,principal,user_id,tool,status,duration_ms,error) '
                'VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                (
                    time.time(),
                    str(namespace),
                    str(principal or 'unknown'),
                    str(user_id) if user_id else None,
                    str(tool),
                    str(status),
                    round(float(duration_ms), 2) if duration_ms is not None else None,
                    str(error)[:500] if error else None,
                ),
            )
            conn.commit()
    except Exception as exc:
        logger.debug('paper_call_telemetry_skipped tool=%s type=%s', tool, type(exc).__name__)


def _float(value, default=0.0):
    if value is None:
        return default
    return float(value)


def _num_or_none(value):
    return None if value is None else float(Decimal(str(value)).quantize(Decimal('.00000001')))


def analytics(
    namespace: str | None = None,
    user_id: str | None = None,
    period: paper_statistics.Period = 'current_cycle',
) -> dict:
    """Return return curve, account activity, MCP call volume, and symbol-level analytics."""
    if period not in paper_statistics.PERIODS:
        raise ValueError('Unsupported analytics period')

    ns = paper.identity(namespace, 'namespace') if namespace else None
    uid = paper.identity(user_id) if user_id else None
    overview = paper_statistics.statistics(ns, uid, period)
    end = overview['period_end']
    start = end - (7 if period == '7d' else 30) * 86400 if period in {'7d', '30d'} else None

    clauses, params = [], []
    if ns is not None:
        clauses.append('a.namespace=%s')
        params.append(ns)
    if uid is not None:
        clauses.append('a.user_id=%s')
        params.append(uid)
    where_acct = ' AND '.join(clauses) or 'TRUE'

    event_conds = [where_acct, 'e.timestamp<=%s']
    event_params = [*params, end]
    cycle_conds = [where_acct, 'c.closed_at<=%s']
    cycle_params = [*params, end]
    if period == 'current_cycle':
        event_conds.append('e.event_id>=a.cycle_start_id')
        cycle_conds.append('c.epoch=a.current_epoch')
    elif start is not None:
        event_conds.append('e.timestamp>=%s')
        event_params.append(start)
        cycle_conds.append('c.closed_at>=%s')
        cycle_params.append(start)

    event_where = ' AND '.join(event_conds)
    cycle_where = ' AND '.join(cycle_conds)

    with store.connection() as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')

        # 1. Equity / realized PnL curve grouped by Beijing date
        curve_rows = conn.execute(
            f"""
            SELECT
                to_char(to_timestamp(e.timestamp) AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD') AS day,
                COALESCE(SUM(e.realized_net), 0) AS realized_net,
                COALESCE(SUM(e.interest), 0) AS interest_paid,
                COALESCE(SUM(e.fee), 0) AS fees,
                COALESCE(SUM(e.notional) FILTER (WHERE e.is_fill), 0) AS volume,
                COUNT(*) FILTER (WHERE e.is_fill) AS fills,
                COUNT(DISTINCT (e.namespace || ':' || e.user_id)) FILTER (WHERE e.is_fill) AS active_users
            FROM paper_statistics_events e
            JOIN paper_statistics_accounts a USING(namespace, user_id)
            WHERE {event_where}
              AND (e.is_fill OR e.is_liquidation OR e.kind = 'interest')
            GROUP BY day
            ORDER BY day ASC
            """,
            event_params,
        ).fetchall()

        equity_curve = []
        cum_realized = 0.0
        cum_after_interest = 0.0
        cum_fees = 0.0
        for row in curve_rows:
            r = record(row)
            d_realized = _float(r['realized_net'])
            d_interest = _float(r['interest_paid'])
            d_net = d_realized - d_interest
            d_fees = _float(r['fees'])
            cum_realized = round(cum_realized + d_realized, 8)
            cum_after_interest = round(cum_after_interest + d_net, 8)
            cum_fees = round(cum_fees + d_fees, 8)
            equity_curve.append({
                'date': r['day'],
                'daily_realized_net': round(d_realized, 8),
                'daily_net_after_interest': round(d_net, 8),
                'daily_fees': round(d_fees, 8),
                'daily_volume': round(_float(r['volume']), 4),
                'daily_fills': int(r['fills'] or 0),
                'daily_active_users': int(r['active_users'] or 0),
                'cumulative_realized_net': cum_realized,
                'cumulative_net_after_interest': cum_after_interest,
                'cumulative_fees': cum_fees,
            })

        # 2. Activity summary & top active accounts
        activity_summary = record(conn.execute(
            f"""
            SELECT
                COUNT(DISTINCT (e.namespace || ':' || e.user_id)) FILTER (WHERE e.is_fill) AS active_accounts,
                COUNT(*) FILTER (WHERE e.is_fill) AS total_fills,
                COALESCE(SUM(e.notional) FILTER (WHERE e.is_fill), 0) AS total_volume
            FROM paper_statistics_events e
            JOIN paper_statistics_accounts a USING(namespace, user_id)
            WHERE {event_where}
            """,
            event_params,
        ).fetchone())

        user_stats_rows = conn.execute(
            f"""
            SELECT
                a.namespace,
                a.user_id,
                (a.current_data->>'net_equity')::numeric AS net_equity,
                (a.current_data->>'performance_pnl')::numeric AS performance_pnl,
                (a.current_data->>'competition_capital')::numeric AS competition_capital,
                COALESCE(ev.fill_count, 0) AS fill_count,
                COALESCE(ev.volume, 0) AS volume,
                COALESCE(ev.fees, 0) AS fees,
                COALESCE(ev.realized_net, 0) AS realized_net,
                COALESCE(ev.interest_paid, 0) AS interest_paid,
                COALESCE(ev.liquidation_count, 0) AS liquidation_count,
                COALESCE(cy.closed_count, 0) AS closed_count,
                COALESCE(cy.win_count, 0) AS win_count,
                ev.last_trade_at
            FROM paper_statistics_accounts a
            LEFT JOIN (
                SELECT
                    e.namespace, e.user_id,
                    COUNT(*) FILTER (WHERE e.is_fill) AS fill_count,
                    COALESCE(SUM(e.notional) FILTER (WHERE e.is_fill), 0) AS volume,
                    COALESCE(SUM(e.fee), 0) AS fees,
                    COALESCE(SUM(e.realized_net), 0) AS realized_net,
                    COALESCE(SUM(e.interest), 0) AS interest_paid,
                    COUNT(*) FILTER (WHERE e.is_liquidation) AS liquidation_count,
                    MAX(e.timestamp) FILTER (WHERE e.is_fill) AS last_trade_at
                FROM paper_statistics_events e
                JOIN paper_statistics_accounts a USING(namespace, user_id)
                WHERE {event_where}
                GROUP BY e.namespace, e.user_id
            ) ev ON ev.namespace = a.namespace AND ev.user_id = a.user_id
            LEFT JOIN (
                SELECT
                    c.namespace, c.user_id,
                    COUNT(*) AS closed_count,
                    COUNT(*) FILTER (WHERE c.net > 0) AS win_count
                FROM paper_statistics_cycles c
                JOIN paper_statistics_accounts a USING(namespace, user_id)
                WHERE {cycle_where}
                GROUP BY c.namespace, c.user_id
            ) cy ON cy.namespace = a.namespace AND cy.user_id = a.user_id
            WHERE {where_acct}
            ORDER BY COALESCE(ev.fill_count, 0) DESC, COALESCE(ev.volume, 0) DESC, a.namespace, a.user_id
            LIMIT 20
            """,
            [*event_params, *cycle_params, *params],
        ).fetchall()

        acct_meta_rows = conn.execute(
            f"""
            SELECT namespace, user_id, payload
            FROM paper_accounts a
            WHERE {where_acct}
            """,
            params,
        ).fetchall()
        acct_meta = {}
        raw_accounts = []
        for row in acct_meta_rows:
            payload = json.loads(row['payload'])
            acct_meta[(row['namespace'], row['user_id'])] = {
                'name': payload.get('name') or row['user_id'],
                'account_type': payload.get('account_type') or ('bot' if row['user_id'].startswith('bot:') else 'user'),
            }
            raw_accounts.append(payload)

        top_users = []
        for row in user_stats_rows:
            r = record(row)
            meta = acct_meta.get((r['namespace'], r['user_id']), {})
            perf_pnl = _num_or_none(r['performance_pnl'])
            cap = _num_or_none(r['competition_capital'])
            ret_pct = round(perf_pnl / cap * 100, 4) if perf_pnl is not None and cap is not None and cap > 0 else None
            closed_cnt = int(r['closed_count'] or 0)
            win_cnt = int(r['win_count'] or 0)
            top_users.append({
                'namespace': r['namespace'],
                'user_id': r['user_id'],
                'name': meta.get('name') or r['user_id'],
                'account_type': meta.get('account_type', 'user'),
                'net_equity': _num_or_none(r['net_equity']),
                'performance_pnl': perf_pnl,
                'return_pct': ret_pct,
                'fill_count': int(r['fill_count'] or 0),
                'volume': round(_float(r['volume']), 4),
                'fees': round(_float(r['fees']), 6),
                'realized_net': round(_float(r['realized_net']) - _float(r['interest_paid']), 6),
                'liquidation_count': int(r['liquidation_count'] or 0),
                'closed_count': closed_cnt,
                'win_count': win_cnt,
                'win_rate': round(win_cnt / closed_cnt * 100, 2) if closed_cnt > 0 else None,
                'last_trade_at': r['last_trade_at'],
            })

        total_accounts = int(overview['current']['account_count'] or 0)
        active_accounts = int(activity_summary['active_accounts'] or 0)
        activity = {
            'active_accounts': active_accounts,
            'total_accounts': total_accounts,
            'active_rate_pct': round(active_accounts / total_accounts * 100, 2) if total_accounts > 0 else 0.0,
            'total_fills': int(activity_summary['total_fills'] or 0),
            'total_volume': round(_float(activity_summary['total_volume']), 4),
            'top_users': top_users,
        }

        # 3. MCP call volume & tool breakdown
        call_clauses, call_params = ['timestamp<=%s'], [end]
        if ns is not None:
            call_clauses.append('namespace=%s')
            call_params.append(ns)
        if uid is not None:
            call_clauses.append('user_id=%s')
            call_params.append(uid)
        call_start = start
        if period == 'current_cycle':
            call_start = overview.get('period_start')
            if call_start is None:
                call_start = end - 30 * 86400
        if call_start is not None:
            call_clauses.append('timestamp>=%s')
            call_params.append(call_start)
        call_where = ' AND '.join(call_clauses)

        call_summary = record(conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_calls,
                COUNT(*) FILTER (WHERE status = 'ok') AS success_calls,
                COUNT(*) FILTER (WHERE status <> 'ok') AS error_calls,
                AVG(duration_ms) AS avg_duration_ms
            FROM paper_tool_calls
            WHERE {call_where}
            """,
            call_params,
        ).fetchone())

        tool_rows = conn.execute(
            f"""
            SELECT
                tool,
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE status = 'ok') AS success,
                COUNT(*) FILTER (WHERE status <> 'ok') AS error,
                AVG(duration_ms) AS avg_duration_ms
            FROM paper_tool_calls
            WHERE {call_where}
            GROUP BY tool
            ORDER BY total DESC, tool ASC
            LIMIT 25
            """,
            call_params,
        ).fetchall()

        call_daily_rows = conn.execute(
            f"""
            SELECT
                to_char(to_timestamp(timestamp) AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD') AS day,
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE status = 'ok') AS success,
                COUNT(*) FILTER (WHERE status <> 'ok') AS error
            FROM paper_tool_calls
            WHERE {call_where}
            GROUP BY day
            ORDER BY day ASC
            """,
            call_params,
        ).fetchall()

        total_calls = int(call_summary['total_calls'] or 0)
        success_calls = int(call_summary['success_calls'] or 0)
        calls = {
            'total_calls': total_calls,
            'success_calls': success_calls,
            'error_calls': int(call_summary['error_calls'] or 0),
            'success_rate_pct': round(success_calls / total_calls * 100, 2) if total_calls > 0 else None,
            'avg_duration_ms': round(float(call_summary['avg_duration_ms']), 2) if call_summary['avg_duration_ms'] is not None else None,
            'by_tool': [
                {
                    'tool': r['tool'],
                    'total': int(r['total'] or 0),
                    'success': int(r['success'] or 0),
                    'error': int(r['error'] or 0),
                    'avg_duration_ms': round(float(r['avg_duration_ms']), 2) if r['avg_duration_ms'] is not None else None,
                }
                for r in tool_rows
            ],
            'daily': [
                {
                    'date': r['day'],
                    'total': int(r['total'] or 0),
                    'success': int(r['success'] or 0),
                    'error': int(r['error'] or 0),
                }
                for r in call_daily_rows
            ],
        }

        # 4. Symbol-level statistics + live exposure
        sym_event_rows = conn.execute(
            f"""
            SELECT
                e.symbol,
                COALESCE(e.market_type, 'swap') AS market_type,
                COUNT(*) FILTER (WHERE e.is_fill) AS fill_count,
                COUNT(*) FILTER (WHERE e.is_liquidation) AS liquidation_count,
                COUNT(DISTINCT (e.namespace || ':' || e.user_id)) AS trader_count,
                COALESCE(SUM(e.notional) FILTER (WHERE e.is_fill), 0) AS volume,
                COALESCE(SUM(e.fee), 0) AS fees,
                COALESCE(SUM(e.realized_net), 0) AS realized_net
            FROM paper_statistics_events e
            JOIN paper_statistics_accounts a USING(namespace, user_id)
            WHERE {event_where}
              AND (e.is_fill OR e.is_liquidation)
              AND COALESCE(e.symbol, '') <> ''
            GROUP BY e.symbol, COALESCE(e.market_type, 'swap')
            """,
            event_params,
        ).fetchall()

        sym_cycle_rows = conn.execute(
            f"""
            SELECT
                c.symbol,
                COALESCE(c.market_type, 'swap') AS market_type,
                COUNT(*) AS closed_count,
                COUNT(*) FILTER (WHERE c.net > 0) AS win_count,
                COUNT(*) FILTER (WHERE c.net < 0) AS loss_count
            FROM paper_statistics_cycles c
            JOIN paper_statistics_accounts a USING(namespace, user_id)
            WHERE {cycle_where}
              AND COALESCE(c.symbol, '') <> ''
            GROUP BY c.symbol, COALESCE(c.market_type, 'swap')
            """,
            cycle_params,
        ).fetchall()

        from .paper_policy import visible
        symbol_map = {}

        def _entry(sym: str, mtype: str) -> dict:
            key = (sym, mtype)
            if key not in symbol_map:
                symbol_map[key] = {
                    'symbol': sym,
                    'market_type': mtype,
                    'fill_count': 0,
                    'liquidation_count': 0,
                    'trader_count': 0,
                    'volume': 0.0,
                    'fees': 0.0,
                    'realized_net': 0.0,
                    'closed_count': 0,
                    'win_count': 0,
                    'loss_count': 0,
                    'win_rate': None,
                    'open_long_count': 0,
                    'open_short_count': 0,
                    'open_long_notional': 0.0,
                    'open_short_notional': 0.0,
                    'open_spot_count': 0,
                    'open_spot_value': 0.0,
                }
            return symbol_map[key]

        for row in sym_event_rows:
            r = record(row)
            item = _entry(r['symbol'], r['market_type'])
            item.update(
                fill_count=int(r['fill_count'] or 0),
                liquidation_count=int(r['liquidation_count'] or 0),
                trader_count=int(r['trader_count'] or 0),
                volume=round(_float(r['volume']), 4),
                fees=round(_float(r['fees']), 6),
                realized_net=round(_float(r['realized_net']), 6),
            )

        for row in sym_cycle_rows:
            r = record(row)
            item = _entry(r['symbol'], r['market_type'])
            closed = int(r['closed_count'] or 0)
            wins = int(r['win_count'] or 0)
            item.update(
                closed_count=closed,
                win_count=wins,
                loss_count=int(r['loss_count'] or 0),
                win_rate=round(wins / closed * 100, 2) if closed > 0 else None,
            )

        for account in raw_accounts:
            for key, pos in (account.get('positions') or {}).items():
                if not visible(pos, account=account, kind='positions', key=key, conn=conn):
                    continue
                sym = pos.get('symbol')
                if not sym:
                    continue
                item = _entry(sym, 'swap')
                mark = _float(pos.get('mark_price', pos.get('entry_price')))
                notional_val = abs(_float(pos.get('amount')) * mark)
                if pos.get('side') == 'SHORT':
                    item['open_short_count'] += 1
                    item['open_short_notional'] = round(item['open_short_notional'] + notional_val, 4)
                else:
                    item['open_long_count'] += 1
                    item['open_long_notional'] = round(item['open_long_notional'] + notional_val, 4)
            for key, holding in (account.get('spot') or {}).items():
                if not visible(holding, account=account, kind='spot', key=key, conn=conn):
                    continue
                sym = holding.get('symbol', key)
                if not sym:
                    continue
                item = _entry(sym, 'spot')
                mark = _float(holding.get('mark_price', holding.get('entry_price')))
                val = abs(_float(holding.get('amount')) * mark)
                item['open_spot_count'] += 1
                item['open_spot_value'] = round(item['open_spot_value'] + val, 4)

        symbols = sorted(
            symbol_map.values(),
            key=lambda x: (
                x['volume'],
                x['fill_count'],
                x['open_long_notional'] + x['open_short_notional'] + x['open_spot_value'],
            ),
            reverse=True,
        )

    return {
        'period': period,
        'scope': {'namespace': ns, 'user_id': uid},
        'overview': overview,
        'equity_curve': equity_curve,
        'activity': activity,
        'calls': calls,
        'symbols': symbols,
    }
