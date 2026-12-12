"""Latest position evidence, shared between scheduler and web processes."""

import hashlib
import json
import logging
import math
import time

from backend import storage
from backend.utils.spot_portfolio import get_config_symbols

logger = logging.getLogger(__name__)


def finite(value):
    try:
        number = float(value)
        return number if math.isfinite(number) and not isinstance(value, bool) else None
    except (ValueError, TypeError, OverflowError):
        return None


def revision(cfg):
    identity = {
        key: cfg.get(key)
        for key in (
            'config_id',
            'mode',
            'exchange',
            'market_type',
            'symbol',
            'symbols',
            'api_key',
            'binance_api_key',
            'okx_api_key',
            'account_id',
            'execution_mode',
        )
    }
    return hashlib.sha256(json.dumps(identity, sort_keys=True, default=str).encode()).hexdigest()


def position(symbol, row):
    side = str(row.get('side', '')).upper()
    qty = finite(row.get('amount'))
    if side not in ('LONG', 'SHORT', 'SPOT') or not qty or qty < 0:
        raise ValueError('Invalid position evidence')
    mark = finite(row.get('mark_price'))
    if mark is not None and mark <= 0:
        mark = None
    return dict(
        symbol=symbol,
        side=side,
        amount=qty,
        entry_price=finite(row.get('entry_price')),
        mark_price=mark,
        unrealized_pnl=finite(row.get('unrealized_pnl')) if mark else None,
    )


def observe(cfg, symbol, positions, observed_at):
    if (
        not isinstance(cfg, dict)
        or not cfg.get('config_id')
        or symbol not in get_config_symbols(cfg)
        or not finite(observed_at)
    ):
        return
    try:
        clean = [position(symbol, item) for item in positions] if positions is not None else []
    except (AttributeError, TypeError, ValueError):
        clean, positions = [], None
    try:
        with storage.get_connection() as conn:
            conn.execute(
                """INSERT INTO dashboard_position_observations AS o
                (config_id,symbol,mode,config_revision,observed_at,complete,positions)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(config_id,symbol) DO UPDATE
                SET mode=excluded.mode,config_revision=excluded.config_revision,observed_at=excluded.observed_at,
                complete=excluded.complete,positions=excluded.positions WHERE excluded.observed_at>o.observed_at""",
                (
                    cfg['config_id'],
                    symbol,
                    cfg.get('mode', 'STRATEGY'),
                    revision(cfg),
                    observed_at,
                    positions is not None,
                    json.dumps(clean, allow_nan=False),
                ),
            )
            conn.commit()
    except Exception as exc:
        logger.warning('Dashboard observation failed: %s', type(exc).__name__)


def fetch_positions(exchange, symbol, cfg):
    started = time.time()
    try:
        rows = exchange.fetch_positions([symbol])
    except Exception:
        observe(cfg, symbol, None, started)
        raise
    positions = []
    try:
        for row in rows:
            if row['symbol'].split(':')[0] != symbol.split(':')[0]:
                raise ValueError('Unrelated position evidence')
            qty = float(row['contracts'])
            if qty:
                positions.append(
                    dict(
                        side=row['side'],
                        amount=qty * float(row.get('contractSize') or 1),
                        entry_price=row.get('entryPrice'),
                        mark_price=row.get('markPrice'),
                        unrealized_pnl=row.get('unrealizedPnl'),
                    )
                )
    except (KeyError, ValueError, TypeError, AttributeError):
        positions = None
    observe(cfg, symbol, positions, started)
    return rows


def summary(cfg, symbols, records):
    unknown = dict(status='unknown', count=None, unrealized_pnl=None, observed_at=None, positions=[])
    if not symbols:
        return unknown
    positions, stamps, currencies = [], [], set()
    for symbol in symbols:
        row = records.get((cfg['config_id'], symbol))
        if (
            not row
            or not row['complete']
            or row['config_revision'] != revision(cfg)
            or not finite(row['observed_at'])
        ):
            return unknown
        stamps.append(row['observed_at'])
        try:
            values = row['positions']
            if isinstance(values, str):
                values = json.loads(values)
            if not isinstance(values, list):
                return unknown
            positions.extend(position(symbol, item) for item in values)
        except (ValueError, TypeError, AttributeError):
            return unknown
        currencies.add(symbol.split('/')[-1].split(':')[0])
    pnl = [item['unrealized_pnl'] for item in positions]
    complete = None not in pnl and (len(currencies) == 1 or not positions)
    return dict(
        status='open' if positions else 'flat',
        count=len(positions),
        positions=positions,
        observed_at=min(stamps),
        unrealized_pnl=finite(sum(pnl)) if complete else None,
    )
