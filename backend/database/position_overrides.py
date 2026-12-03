"""Persistence helpers for manual position history overrides and additions."""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
import json
import math

from backend import database, storage


def _clean_number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _parse_fees_json(raw: str | None) -> dict[str, float] | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    fees: dict[str, float] = {}
    for currency, amount in parsed.items():
        code = str(currency or '').strip()
        num = _clean_number(amount)
        if code and num is not None:
            fees[code] = num
    return fees


def _row_to_dict(row) -> dict:
    item = dict(row)
    item['fees_by_currency'] = _parse_fees_json(item.pop('fees_by_currency_json', None))
    return item


def list_position_overrides(config_id: str, *, conn=None) -> dict[str, dict]:
    """Return manual position history overrides keyed by position_id."""
    with (nullcontext(conn) if conn is not None else database.get_db_conn()) as db:
        if 'position_history_overrides' not in storage.table_names(db):
            return {}
        rows = db.execute(
            '''SELECT config_id, position_id, override_type, symbol, side, status,
                      opened_at, closed_at, entered_quantity, remaining_quantity,
                      realized_pnl_before_fees, fees_by_currency_json,
                      realized_net_pnl, avg_entry_price, avg_exit_price, remaining_cost,
                      currency, note, updated_at
               FROM position_history_overrides
               WHERE config_id = %s
               ORDER BY updated_at DESC, storage_id DESC''',
            (config_id,),
        ).fetchall()
    return {row['position_id']: _row_to_dict(row) for row in rows}


def get_position_override(config_id: str, position_id: str, *, conn=None) -> dict | None:
    """Fetch one manual override if present."""
    with (nullcontext(conn) if conn is not None else database.get_db_conn()) as db:
        if 'position_history_overrides' not in storage.table_names(db):
            return None
        row = db.execute(
            '''SELECT config_id, position_id, override_type, symbol, side, status,
                      opened_at, closed_at, entered_quantity, remaining_quantity,
                      realized_pnl_before_fees, fees_by_currency_json,
                      realized_net_pnl, avg_entry_price, avg_exit_price, remaining_cost,
                      currency, note, updated_at
               FROM position_history_overrides
               WHERE config_id = %s AND position_id = %s''',
            (config_id, position_id),
        ).fetchone()
    return _row_to_dict(row) if row else None


def upsert_position_override(config_id: str, position_id: str, payload: dict) -> dict:
    """Create or replace a manual position history override."""
    now_iso = datetime.now(timezone.utc).isoformat()
    fees = payload.get('fees_by_currency')
    fees_json = json.dumps(
        {str(k).strip(): float(v) for k, v in fees.items() if str(k).strip() and _clean_number(v) is not None},
        ensure_ascii=False,
    ) if isinstance(fees, dict) else None
    record = {
        'config_id': config_id,
        'position_id': position_id,
        'override_type': payload['override_type'],
        'symbol': payload.get('symbol'),
        'side': payload.get('side'),
        'status': payload.get('status'),
        'opened_at': payload.get('opened_at'),
        'closed_at': payload.get('closed_at'),
        'entered_quantity': _clean_number(payload.get('entered_quantity')),
        'remaining_quantity': _clean_number(payload.get('remaining_quantity')),
        'realized_pnl_before_fees': _clean_number(payload.get('realized_pnl_before_fees')),
        'fees_by_currency_json': fees_json,
        'realized_net_pnl': _clean_number(payload.get('realized_net_pnl')),
        'avg_entry_price': _clean_number(payload.get('avg_entry_price')),
        'avg_exit_price': _clean_number(payload.get('avg_exit_price')),
        'remaining_cost': _clean_number(payload.get('remaining_cost')),
        'currency': payload.get('currency'),
        'note': payload.get('note'),
        'updated_at': now_iso,
    }
    with database.get_db_conn() as conn:
        conn.execute(
            '''INSERT INTO position_history_overrides (
                   config_id, position_id, override_type, symbol, side, status,
                   opened_at, closed_at, entered_quantity, remaining_quantity,
                   realized_pnl_before_fees, fees_by_currency_json,
                   realized_net_pnl, avg_entry_price, avg_exit_price, remaining_cost,
                   currency, note, updated_at
               ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (config_id, position_id) DO UPDATE SET
                   override_type = excluded.override_type,
                   symbol = excluded.symbol,
                   side = excluded.side,
                   status = excluded.status,
                   opened_at = excluded.opened_at,
                   closed_at = excluded.closed_at,
                   entered_quantity = excluded.entered_quantity,
                   remaining_quantity = excluded.remaining_quantity,
                   realized_pnl_before_fees = excluded.realized_pnl_before_fees,
                   fees_by_currency_json = excluded.fees_by_currency_json,
                   realized_net_pnl = excluded.realized_net_pnl,
                   avg_entry_price = excluded.avg_entry_price,
                   avg_exit_price = excluded.avg_exit_price,
                   remaining_cost = excluded.remaining_cost,
                   currency = excluded.currency,
                   note = excluded.note,
                   updated_at = excluded.updated_at''',
            (
                record['config_id'],
                record['position_id'],
                record['override_type'],
                record['symbol'],
                record['side'],
                record['status'],
                record['opened_at'],
                record['closed_at'],
                record['entered_quantity'],
                record['remaining_quantity'],
                record['realized_pnl_before_fees'],
                record['fees_by_currency_json'],
                record['realized_net_pnl'],
                record['avg_entry_price'],
                record['avg_exit_price'],
                record['remaining_cost'],
                record['currency'],
                record['note'],
                record['updated_at'],
            ),
        )
        conn.commit()
    return _row_to_dict(record)


def delete_position_override(config_id: str, position_id: str) -> bool:
    """Delete an override row; returns True when a row was removed."""
    with database.get_db_conn() as conn:
        if 'position_history_overrides' not in storage.table_names(conn):
            return False
        deleted = conn.execute(
            'DELETE FROM position_history_overrides WHERE config_id = %s AND position_id = %s',
            (config_id, position_id),
        ).rowcount
        conn.commit()
    return bool(deleted)
