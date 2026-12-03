"""Local evidence adapters for the position history, manual overrides, and spot statistics APIs."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from uuid import uuid4

from backend import database
from backend.config import config
from backend.database.position_overrides import (
    delete_position_override,
    list_position_overrides,
    upsert_position_override,
)
from backend.utils.fill_classification import classify_fill
from backend.utils.position_history import build_positions, iso_time, numeric, timestamp
from backend.utils.spot_portfolio import get_config_symbols
from backend.utils.spot_valuation import spot_fill_events, spot_orders


def _real_events(conn, config_id, symbols, scope, end_ms):
    from backend.utils.execution_cycles import reconstruct_cycles

    rows = conn.execute('''SELECT f.*, l.role, l.payload AS metadata FROM execution_fills f
        LEFT JOIN execution_order_links l ON l.account_scope=f.account_scope
          AND l.symbol=f.symbol AND l.order_id=f.order_id
        WHERE f.config_id=%s AND f.account_scope=%s AND f.timestamp_ms<=%s
          AND (f.symbol=ANY(%s) OR split_part(f.symbol,':',1)=ANY(%s))
        ORDER BY f.timestamp_ms,LENGTH(f.trade_id),f.trade_id''',
        (config_id, scope, end_ms, symbols, [s for s in symbols if ':' not in s])).fetchall()

    owned_keys = {(r['symbol'], str(r['trade_id'])) for r in rows}
    # Reuse the existing account-aware cycle audit to detect mixed ownership and
    # fetch external/unattributed fills that closed or modified an owned cycle so
    # subsequent positions on the same symbol/side are not swallowed into it.
    foreign, incomplete, incomplete_trades = set(), set(), set()
    external_trades_by_symbol: dict[str, set[str]] = {}
    for symbol in {r['symbol'] for r in rows}:
        cycles = reconstruct_cycles(config_id, 0, end_ms + 1, scope, symbol, read_conn=conn, include_protection=False)
        for cycle in cycles['excluded_cycles'] + cycles['completed'] + cycles['open_cycles']:
            if cycle.get('incomplete'):
                incomplete_trades.update((symbol, str(e['trade_id'])) for e in cycle['events'])
            has_owned = any(e['owner_known'] for e in cycle['events'])
            if cycle.get('foreign_entry') or any(not e['owner_known'] for e in cycle['events']):
                foreign.update((symbol, str(e['trade_id'])) for e in cycle['events'])
            if has_owned:
                for e in cycle['events']:
                    key = (symbol, str(e['trade_id']))
                    if not e['owner_known'] and key not in owned_keys:
                        external_trades_by_symbol.setdefault(symbol, set()).add(str(e['trade_id']))
        if not cycles['scan_complete']:
            incomplete.add(symbol)

    combined_rows = list(rows)
    for symbol, trade_ids in external_trades_by_symbol.items():
        if not trade_ids:
            continue
        extra_rows = conn.execute(
            '''SELECT f.*, l.role, l.payload AS metadata FROM execution_fills f
               LEFT JOIN execution_order_links l ON l.account_scope=f.account_scope
                 AND l.symbol=f.symbol AND l.order_id=f.order_id
               WHERE f.account_scope=%s AND f.symbol=%s AND f.trade_id=ANY(%s)
               ORDER BY f.timestamp_ms, LENGTH(f.trade_id), f.trade_id''',
            (scope, symbol, sorted(trade_ids)),
        ).fetchall()
        combined_rows.extend(extra_rows)

    deduped = {}
    for row in combined_rows:
        deduped.setdefault((row['symbol'], str(row['trade_id'])), row)
    ordered_rows = sorted(
        deduped.values(),
        key=lambda r: (r['timestamp_ms'] or 0, len(str(r['trade_id'])), str(r['trade_id'])),
    )

    events = []
    for index, row in enumerate(ordered_rows):
        payload, metadata = json.loads(row['payload']), json.loads(row['metadata'] or '{}')
        role, side = classify_fill(payload, metadata, row['role'])
        key = (row['symbol'], str(row['trade_id']))
        is_external = key not in owned_keys
        issues = []
        if is_external or key in foreign:
            issues.append('foreign_activity')
        if row['symbol'] in incomplete or key in incomplete_trades:
            issues.append('history_incomplete')
        if not role or side not in {'LONG', 'SHORT'}:
            issues.append('unknown_execution')
        events.append(dict(
            event_id=f"trade:{row['trade_id']}",
            trade_id=str(row['trade_id']),
            order_id=row['order_id'],
            symbol=row['symbol'],
            side=side or 'UNKNOWN',
            kind='entry' if role == 'entry' else 'exit' if role else 'unknown',
            timestamp_ms=row['timestamp_ms'],
            sequence=index,
            quantity=numeric(payload.get('base_amount', payload.get('amount'))),
            price=numeric(payload.get('price')),
            pnl=numeric(payload.get('realized_pnl')) if role != 'entry' else 0.0,
            fees=payload.get('fees') or ([payload['fee']] if payload.get('fee') else []),
            source='execution_fills_external' if is_external else 'execution_fills',
            reason=metadata.get('reason'),
            issues=issues,
            is_fill=True,
            unattributed=is_external and row['config_id'] is None,
        ))
    return events


def _mock_events(conn, config_id, symbols):
    rows = [dict(r) for r in conn.execute('''SELECT * FROM orders WHERE config_id=%s
        AND symbol=ANY(%s) AND trade_mode='STRATEGY'
        AND event_type IN ('ENTRY_FILLED','MANUAL_CLOSE','SL_HIT','TP_HIT') ORDER BY timestamp,id''',
        (config_id, symbols))]
    events, entries, exits = [], set(), set()
    for row in rows:
        entry = row['event_type'] == 'ENTRY_FILLED'
        oid = row['parent_order_id'] or row['order_id']
        (entries if entry else exits).add(oid)
        side = 'LONG' if 'BUY' in row['side'] or 'LONG' in row['side'] else 'SHORT'
        events.append(dict(event_id=f"event:{row['id']}", trade_id=row['order_id'], order_id=oid,
            symbol=row['symbol'], side=side, kind='entry' if entry else 'exit',
            timestamp_ms=timestamp(row['timestamp']), sequence=row['id'], quantity=numeric(row['amount']),
            price=numeric(row['entry_price']), pnl=0.0 if entry else numeric(row['realized_pnl']),
            fees=[], source='mock_event', reason=row['reason'], is_fill=True))
    histories = {r['position_key']: dict(r) for r in conn.execute('''SELECT * FROM position_history
        WHERE config_id=%s AND symbol=ANY(%s) AND source='mock_order' ''', (config_id, symbols))}
    for row in conn.execute('SELECT * FROM mock_orders WHERE config_id=%s AND symbol=ANY(%s)', (config_id, symbols)):
        if not row['is_filled'] and not (row['filled_amount'] or 0) > 0:
            continue
        side = 'LONG' if 'BUY' in row['side'] else 'SHORT'
        prior = histories.get(row['order_id'], {})
        if row['order_id'] not in entries:
            # Order timestamp / activation is not evidence of actual execution.
            events.append(dict(event_id=f"legacy-entry:{row['order_id']}", trade_id=None,
                order_id=row['order_id'], symbol=row['symbol'], side=side, kind='entry', timestamp_ms=None,
                quantity=numeric(row['filled_amount'] or prior.get('amount') or row['amount']),
                price=numeric(row['price']), pnl=0.0, fees=[], source='mock_order', is_fill=False,
                reason=row['reason'], issues=['incomplete_fill_details']))
        if row['status'] == 'CLOSED' and row.get('execution_mode') != 'independent_exits' and row['order_id'] not in exits:
            events.append(dict(event_id=f"legacy-exit:{row['order_id']}", trade_id=None,
                order_id=row['order_id'], symbol=row['symbol'], side=side, kind='exit',
                timestamp_ms=timestamp(row['close_time']), quantity=numeric(row['amount']),
                price=numeric(row['close_price']), pnl=numeric(row['realized_pnl']), fees=[],
                source='mock_order', is_fill=False, issues=['incomplete_fill_details']))
    return events


def _spot_events(conn, config_id, symbols, cfg):
    events, invested, errors = [], {}, {}
    for symbol in symbols:
        try:
            orders = spot_orders(conn, config_id, symbol, evidence_only=True)
            buys = [order['cost'] for order in orders.values() if order['side'] == 'buy']
            invested[symbol] = sum(buys) if all(value is not None for value in buys) else None
            fills = spot_fill_events(conn, config_id, symbol, orders, strict=False)
        except ValueError as exc:
            invested[symbol] = None
            errors[symbol] = str(exc)
            # Raw known executions are still evidence when cumulative totals
            # conflict. No invented residual execution is added in this case.
            fills = [dict(order_id=r['order_id'], trade_id=r['trade_id'], evidence_id=f"trade:{r['trade_id']}",
                side=r['side'], quantity=r['amount'], cost=r['cost'], timestamp=r['timestamp'],
                fee=r['fee'], fee_currency=r['fee_currency'], coarse=False) for r in conn.execute('''
                SELECT t.* FROM trade_history t WHERE t.symbol=%s AND t.config_id=%s
                AND EXISTS (SELECT 1 FROM orders o WHERE o.order_id=t.order_id AND o.symbol=t.symbol
                    AND o.config_id=%s AND o.trade_mode='SPOT_DCA') ORDER BY t.timestamp,t.storage_id''',
                (symbol, config_id, config_id))]
        for index, fill in enumerate(fills):
            amount, value = numeric(fill['quantity']), numeric(fill['cost'])
            issues = ['incomplete_fill_details'] if fill.get('coarse') else []
            if symbol in errors:
                issues.append('conflicting_evidence')
            events.append(dict(event_id=fill['evidence_id'], trade_id=fill.get('trade_id'),
                order_id=fill['order_id'], symbol=symbol, side='SPOT',
                kind='entry' if fill['side'] == 'buy' else 'exit', timestamp_ms=timestamp(fill['timestamp']),
                sequence=index, quantity=amount, cost=value, price=value / amount if amount and value is not None else None,
                fees=[dict(cost=fill['fee'], currency=fill['fee_currency'])] if fill.get('fee_currency') else [],
                source='trade_history' if not fill.get('coarse') else 'order_total', issues=issues,
                is_fill=not fill.get('coarse'), ambiguous_time=bool(fill.get('coarse') and fill.get('first_time') != fill.get('last_time'))))
        revisions = [dict(r) for r in conn.execute('''SELECT * FROM spot_cost_basis_revisions
            WHERE config_id=%s AND symbol=%s ORDER BY revision''', (config_id, symbol))]
        current = conn.execute('SELECT * FROM spot_cost_basis WHERE config_id=%s AND symbol=%s', (config_id, symbol)).fetchone()
        if current and not any(r['revision'] == current['revision'] and r['updated_at'] == current['updated_at'] for r in revisions):
            revisions.append(dict(current))
        if symbol == cfg.get('symbol') and numeric(cfg.get('initial_qty')):
            quantity = numeric(cfg['initial_qty'])
            cost = quantity * numeric(cfg['manual_avg_cost']) if numeric(cfg['manual_avg_cost']) else numeric(cfg['initial_cost'])
            # A legacy baseline has no start time; it is not a historical buy.
            events.append(dict(event_id='legacy-basis', symbol=symbol, side='SPOT', kind='calibration',
                timestamp_ms=None, quantity=quantity, cost=cost, fees=[], is_fill=False, source='legacy_basis', initial=True))
        for revision in revisions:
            events.append(dict(event_id=f"basis:{revision['revision']}:{revision['updated_at']}",
                symbol=symbol, side='SPOT', kind='calibration', timestamp_ms=timestamp(revision['updated_at']),
                sequence=10**12, quantity=revision['quantity'], cost=revision['quantity'] * revision['avg_cost'],
                price=revision['avg_cost'], fees=[], is_fill=False, source='cost_basis'))
    # Attach stored reasons without inferring a reason from a later outcome.
    reasons = {}
    for row in conn.execute('''SELECT symbol,order_id,reason FROM orders WHERE config_id=%s
        AND trade_mode='SPOT_DCA' AND symbol=ANY(%s) AND COALESCE(event_type,'ORDER_CREATED')='ORDER_CREATED'
        ORDER BY id''', (config_id, symbols)):
        reasons.setdefault((row['symbol'], row['order_id']), row['reason'])
    for event in events:
        event['reason'] = reasons.get((event['symbol'], event.get('order_id')))
    return events, invested, errors


def _quote_currency(symbol: str | None) -> str:
    if not symbol:
        return 'USDT'
    if ':' in symbol:
        return symbol.split(':')[-1]
    if '/' in symbol:
        return symbol.split('/')[-1]
    return 'USDT'


def _compute_net_from_gross_and_fees(gross: float | None, fees: dict[str, float], currency: str | None) -> float | None:
    if gross is None or not currency:
        return None
    if set(fees) - {currency}:
        return None
    return gross - fees.get(currency, 0.0)


def _normalize_iso_timestamp(value: str | None) -> str | None:
    if value is None or str(value).strip() == '':
        return None
    ms = timestamp(value)
    if ms is None:
        raise ValueError(f'Invalid timestamp: {value}')
    return iso_time(ms)


def _holding_seconds(opened_at: str | None, closed_at: str | None, status: str, end_ms: int) -> float | None:
    start_ms = timestamp(opened_at)
    if start_ms is None:
        return None
    if closed_at:
        end = timestamp(closed_at)
        return max(0.0, (end - start_ms) / 1000) if end is not None else None
    if status == 'open':
        return max(0.0, (end_ms - start_ms) / 1000)
    return None


def _apply_edit_override(pos: dict, override: dict, end_ms: int) -> dict:
    updated = dict(pos)
    for field in ('symbol', 'side', 'status', 'opened_at', 'closed_at', 'currency'):
        if override.get(field) is not None:
            updated[field] = override[field]
    for field in ('entered_quantity', 'remaining_quantity', 'realized_pnl_before_fees',
                  'avg_entry_price', 'avg_exit_price', 'remaining_cost'):
        if override.get(field) is not None:
            updated[field] = override[field]
    if override.get('fees_by_currency') is not None:
        updated['fees_by_currency'] = dict(override['fees_by_currency'])
    if override.get('realized_net_pnl') is not None:
        updated['realized_net_pnl'] = override['realized_net_pnl']
    elif override.get('realized_pnl_before_fees') is not None or override.get('fees_by_currency') is not None:
        updated['realized_net_pnl'] = _compute_net_from_gross_and_fees(
            updated.get('realized_pnl_before_fees'),
            updated.get('fees_by_currency') or {},
            updated.get('currency'),
        )
    if updated['status'] == 'closed' and updated.get('remaining_quantity') is None:
        updated['remaining_quantity'] = 0.0
    updated['holding_seconds'] = _holding_seconds(
        updated.get('opened_at'), updated.get('closed_at'), updated.get('status'), end_ms
    )
    updated['last_event_at'] = updated.get('closed_at') or updated.get('opened_at') or updated.get('last_event_at')
    updated['manual_override'] = True
    updated['override_type'] = 'edit'
    updated['manual_note'] = override.get('note')
    if updated['status'] != 'unconfirmed':
        updated['issues'] = []
        updated['complete'] = True
    else:
        updated['complete'] = False
    return updated


def _build_manual_position(config_id: str, mode: str, symbols: list[str], override: dict, end_ms: int) -> dict:
    symbol = override.get('symbol') or (symbols[0] if symbols else 'BTC/USDT')
    currency = override.get('currency') or _quote_currency(symbol)
    status = override.get('status') or 'closed'
    side = override.get('side') or ('SPOT' if mode == 'SPOT_DCA' else 'SHORT')
    opened_at = override.get('opened_at')
    closed_at = override.get('closed_at')
    entered_quantity = override.get('entered_quantity')
    remaining_quantity = (
        override['remaining_quantity']
        if override.get('remaining_quantity') is not None
        else (0.0 if status == 'closed' else entered_quantity)
    )
    gross = override.get('realized_pnl_before_fees')
    fees = dict(override.get('fees_by_currency') or {})
    net = (
        override['realized_net_pnl']
        if override.get('realized_net_pnl') is not None
        else _compute_net_from_gross_and_fees(gross, fees, currency)
    )
    last_event_at = closed_at or opened_at or override.get('updated_at')
    position_id = override['position_id']
    event = dict(
        event_id=f'manual:{position_id}',
        kind='calibration',
        timestamp=last_event_at,
        trade_id=None,
        order_id=None,
        quantity=entered_quantity,
        price=override.get('avg_entry_price'),
        quantity_before=0.0,
        quantity_after=remaining_quantity,
        realized_pnl_before_fees=gross,
        realized_net_pnl=net,
        fees=[dict(cost=amount, currency=cur) for cur, amount in fees.items()],
        source='manual_position',
        reason=override.get('note') or '手动补充持仓记录',
        issues=[],
        is_fill=False,
        unattributed=False,
    )
    return dict(
        position_id=position_id,
        config_id=config_id,
        mode=mode,
        symbol=symbol,
        side=side,
        status=status,
        opened_at=opened_at,
        closed_at=closed_at,
        last_event_at=last_event_at,
        holding_seconds=_holding_seconds(opened_at, closed_at, status, end_ms),
        entered_quantity=entered_quantity,
        remaining_quantity=remaining_quantity,
        realized_pnl_before_fees=gross,
        realized_net_pnl=net,
        avg_entry_price=override.get('avg_entry_price'),
        avg_exit_price=override.get('avg_exit_price'),
        remaining_cost=override.get('remaining_cost'),
        currency=currency,
        fees_by_currency=fees,
        complete=status != 'unconfirmed',
        issues=[],
        manual_override=True,
        manual_note=override.get('note'),
        override_type='manual',
        unattributed_trade_ids=[],
        events=[event],
    )


def _apply_position_overrides(positions: list[dict], overrides: dict[str, dict], *,
                              config_id: str, mode: str, symbols: list[str], end_ms: int) -> list[dict]:
    if not overrides:
        return positions
    merged = []
    seen_ids = set()
    for pos in positions:
        pid = pos['position_id']
        ov = overrides.get(pid)
        if not ov:
            merged.append(pos)
            continue
        seen_ids.add(pid)
        if ov['override_type'] == 'hidden':
            continue
        if ov['override_type'] == 'edit':
            merged.append(_apply_edit_override(pos, ov, end_ms))
        else:
            merged.append(_build_manual_position(config_id, mode, symbols, ov, end_ms))
    for pid, ov in overrides.items():
        if pid in seen_ids or ov['override_type'] != 'manual':
            continue
        merged.append(_build_manual_position(config_id, mode, symbols, ov, end_ms))
    return sorted(
        merged,
        key=lambda r: (
            r['status'] == 'open',
            timestamp(r.get('last_event_at')) or timestamp(r.get('closed_at')) or timestamp(r.get('opened_at')) or 0,
            r['position_id'],
        ),
        reverse=True,
    )


def read_position_history(config_id: str, *, cfg=None, now=None, include_base: bool = False) -> dict:
    cfg = cfg or config.get_config_by_id(config_id)
    if not cfg:
        raise FileNotFoundError('Config not found')
    mode, symbols = cfg.get('mode', 'STRATEGY'), get_config_symbols(cfg)
    now = now or datetime.now(timezone.utc)
    end_ms = int(now.timestamp() * 1000)
    scope = f'{mode}:{config_id}'
    if mode == 'REAL':
        from backend.utils.trade_evidence import configured_account_scope
        scope = configured_account_scope(config_id)
    # All source reads share a consistent, read-only database snapshot.
    with database.get_db_conn() as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        invested, errors = {}, {}
        if mode == 'REAL':
            events = _real_events(conn, config_id, symbols, scope, end_ms)
        elif mode == 'SPOT_DCA':
            events, invested, errors = _spot_events(conn, config_id, symbols, cfg)
        else:
            events = _mock_events(conn, config_id, symbols)
        overrides = list_position_overrides(config_id, conn=conn)
    base_positions = build_positions(config_id, mode, scope, events, now_ms=end_ms)
    positions = _apply_position_overrides(
        base_positions, overrides, config_id=config_id, mode=mode, symbols=symbols, end_ms=end_ms
    )
    all_symbols = sorted(set(symbols) | {p['symbol'] for p in positions if p.get('symbol')})
    payload = dict(
        config_id=config_id,
        mode=mode,
        symbols=all_symbols,
        as_of=iso_time(end_ms),
        history_scope='all_recorded_task',
        positions=positions,
        invested=invested,
        errors=errors,
        complete=not errors and all(p['complete'] for p in positions),
    )
    if include_base:
        payload['base_positions'] = base_positions
        payload['overrides'] = overrides
    return payload


def position_page(config_id: str, *, symbol=None, status=None, page=1, per_page=20) -> dict:
    data = read_position_history(config_id)
    rows = [p for p in data['positions'] if (symbol is None or p['symbol'] == symbol)
            and (status is None or p['status'] == status)]
    items = [{k: v for k, v in row.items() if k != 'events'} for row in rows[(page-1)*per_page:page*per_page]]
    return dict(success=True, items=items, total=len(rows), page=page, per_page=per_page,
                symbols=data['symbols'], as_of=data['as_of'], complete=data['complete'], errors=data['errors'])


def position_detail(config_id: str, position_id: str) -> dict:
    data = read_position_history(config_id)
    row = next((p for p in data['positions'] if p['position_id'] == position_id), None)
    if row is None:
        raise FileNotFoundError('Position not found in this task')
    return dict(success=True, position=row, as_of=data['as_of'])


def _validate_override_fields(payload: dict) -> dict:
    cleaned = dict(payload)
    cleaned['opened_at'] = _normalize_iso_timestamp(payload.get('opened_at'))
    cleaned['closed_at'] = _normalize_iso_timestamp(payload.get('closed_at'))
    if cleaned['opened_at'] and cleaned['closed_at'] and timestamp(cleaned['closed_at']) < timestamp(cleaned['opened_at']):
        raise ValueError('Closed time must not be earlier than opened time')
    for field in ('entered_quantity', 'remaining_quantity', 'avg_entry_price', 'avg_exit_price', 'remaining_cost'):
        val = cleaned.get(field)
        if val is not None and (numeric(val) is None or numeric(val) < 0):
            raise ValueError(f'{field} must be a non-negative finite number')
    for field in ('realized_pnl_before_fees', 'realized_net_pnl'):
        val = cleaned.get(field)
        if val is not None and numeric(val) is None:
            raise ValueError(f'{field} must be a finite number')
    fees = cleaned.get('fees_by_currency')
    if fees is not None:
        normalized_fees = {}
        for cur, amt in fees.items():
            code = str(cur or '').strip().upper()
            num = numeric(amt)
            if not code or num is None:
                raise ValueError('Fee currency and amount must be valid')
            normalized_fees[code] = num
        cleaned['fees_by_currency'] = normalized_fees
    return cleaned


def save_position_override(config_id: str, position_id: str, payload: dict) -> dict:
    cfg = config.get_config_by_id(config_id)
    if not cfg:
        raise FileNotFoundError('Config not found')
    existing = read_position_history(config_id, cfg=cfg, include_base=True)
    known_ids = {p['position_id'] for p in existing['base_positions']} | set(existing['overrides'].keys())
    if position_id not in known_ids:
        raise FileNotFoundError('Position not found in this task')
    cleaned = _validate_override_fields(payload)
    if existing['overrides'].get(position_id, {}).get('override_type') == 'manual' and cleaned.get('override_type') == 'edit':
        cleaned['override_type'] = 'manual'
    upsert_position_override(config_id, position_id, cleaned)
    if cleaned['override_type'] == 'hidden':
        return {'success': True, 'hidden': True, 'position_id': position_id}
    return position_detail(config_id, position_id)


def create_manual_position(config_id: str, payload: dict) -> dict:
    cfg = config.get_config_by_id(config_id)
    if not cfg:
        raise FileNotFoundError('Config not found')
    cleaned = _validate_override_fields({**payload, 'override_type': 'manual'})
    cleaned['currency'] = cleaned.get('currency') or _quote_currency(cleaned.get('symbol'))
    position_id = f'manual:{uuid4().hex}'
    upsert_position_override(config_id, position_id, cleaned)
    return position_detail(config_id, position_id)


def remove_position_override(config_id: str, position_id: str) -> dict:
    cfg = config.get_config_by_id(config_id)
    if not cfg:
        raise FileNotFoundError('Config not found')
    deleted = delete_position_override(config_id, position_id)
    if not deleted:
        raise FileNotFoundError('Manual override not found for this position')
    return {'success': True, 'deleted': True, 'position_id': position_id}


def claim_unattributed_position_fills(config_id: str, position_id: str) -> dict:
    cfg = config.get_config_by_id(config_id)
    if not cfg:
        raise FileNotFoundError('Config not found')
    if cfg.get('mode') != 'REAL':
        raise ValueError('Only real-trading positions support claiming unattributed fills')
    detail = position_detail(config_id, position_id)['position']
    trade_ids = list(detail.get('unattributed_trade_ids') or [])
    if not trade_ids:
        raise ValueError('No unattributed fills found for this position')

    from backend.storage import lock_scope
    from backend.utils.execution_history_work import request_history
    from backend.utils.trade_evidence import configured_account_scope

    scope = configured_account_scope(config_id)
    symbol = detail['symbol']
    side = detail['side']
    with database.get_db_conn() as conn:
        lock_scope(conn, 'execution-source', scope, symbol)
        rows = conn.execute(
            '''SELECT trade_id, order_id, payload FROM execution_fills
               WHERE account_scope=%s AND symbol=%s AND trade_id=ANY(%s) AND config_id IS NULL''',
            (scope, symbol, trade_ids),
        ).fetchall()
        if not rows:
            raise ValueError('Target fills have already been attributed')
        claimed_ids = [str(r['trade_id']) for r in rows]
        conn.execute(
            '''UPDATE execution_fills SET config_id=%s
               WHERE account_scope=%s AND symbol=%s AND trade_id=ANY(%s) AND config_id IS NULL''',
            (config_id, scope, symbol, claimed_ids),
        )
        for row in rows:
            order_id = str(row['order_id'] or '').strip()
            if not order_id:
                continue
            existing_link = conn.execute(
                'SELECT 1 FROM execution_order_links WHERE account_scope=%s AND symbol=%s AND order_id=%s',
                (scope, symbol, order_id),
            ).fetchone()
            if existing_link:
                continue
            fill_payload = json.loads(row['payload'] or '{}')
            action = str(fill_payload.get('side') or '').lower()
            role = 'entry' if (action == 'buy') == (side == 'LONG') else 'agent_exit'
            conn.execute(
                '''INSERT INTO execution_order_links(account_scope,symbol,order_id,config_id,role,payload)
                   VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(account_scope,symbol,order_id) DO NOTHING''',
                (
                    scope,
                    symbol,
                    order_id,
                    config_id,
                    role,
                    json.dumps({'side': side, 'source': 'manual_claim', 'exchange_channel': 'regular'}),
                ),
            )
        request_history(config_id, scope, symbol, conn=conn)
        conn.commit()
    return {'success': True, 'claimed_count': len(claimed_ids), 'claimed_trade_ids': claimed_ids}


def spot_statistics(config_id: str, *, cfg=None, now=None) -> dict:
    data = read_position_history(config_id, cfg=cfg, now=now)
    end = timestamp(data['as_of'])
    events = [event for p in data['positions'] for event in p['events'] if event['kind'] != 'calibration']
    total = sum(data['invested'].values()) if all(v is not None for v in data['invested'].values()) else None
    def summarize(symbol, since):
        all_events = [e for e in events if symbol is None or e['symbol'] == symbol]
        selected = [e for e in all_events if (since == 0 if e.get('timestamp_ms') is None else since <= e['timestamp_ms'] <= end)]
        actual = [e for e in selected if e['is_fill']]
        exits = [e for e in selected if e['kind'] in {'exit', 'reduce', 'close'}]
        untimed = any(e.get('timestamp_ms') is None or e.get('ambiguous_time') for e in all_events)
        incomplete = any(not e['is_fill'] for e in selected) or bool(since and untimed)
        known = sum(e['realized_net_pnl'] for e in exits if e['realized_net_pnl'] is not None)
        net_known = (not any(e['realized_net_pnl'] is None for e in exits) and not (since and untimed)
                     and not (data['errors'] if symbol is None else symbol in data['errors']))
        fees = {}
        for event in selected:
            for fee in event['fees']:
                if numeric(fee.get('cost')) is not None and fee.get('currency'):
                    fees[fee['currency']] = fees.get(fee['currency'], 0.0) + fee['cost']
        return dict(buy_fill_count=sum(e['kind'] in {'entry', 'add'} for e in actual),
                    sell_fill_count=sum(e['kind'] in {'exit', 'reduce', 'close'} for e in actual),
                    fill_count=len(actual), counts_complete=not incomplete,
                    realized_net_pnl=known if net_known else None, known_realized_net_pnl=known,
                    fees_by_currency=fees, complete=not incomplete and net_known,
                    issues=sorted({issue for e in selected for issue in e['issues']} | ({'missing_execution_time'} if since and untimed else set())))
    return dict(as_of=data['as_of'], cumulative_buy_amount=total,
        currency=data['symbols'][0].split('/')[-1],
        by_symbol=[dict(symbol=s, cumulative_buy_amount=data['invested'].get(s),
            investment_share_pct=data['invested'][s] / total * 100 if total and data['invested'].get(s) is not None else None,
            seven_days=summarize(s, end-7*86400000), all_history=summarize(s, 0)) for s in data['symbols']],
        seven_days=summarize(None, end-7*86400000), all_history=summarize(None, 0), errors=data['errors'])
