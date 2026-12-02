"""Regression tests for cycle reconstruction speedups, spot min order limits, and indicator upgrades."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

from backend import database
from backend.agent.agent_models import OpenOrderSpotDCA
from backend.agent.agent_tools import open_position_spot_dca
from backend.utils import execution_cycles
from backend.utils.formatters import format_market_data_to_text
from backend.utils.indicators import build_agent_indicator_context, calc_atr, calc_emas, calc_macd, calc_rsi
from backend.utils.spot_execution import (
    current_spot_cycle_id,
    ensure_spot_budget_cycle,
    format_spot_order_limits_text,
    spot_budget_status,
    spot_symbol_order_limits,
    validate_spot_buy_limits,
)


def test_reconstruct_cycles_inlines_ordinary_rows_and_skips_protection(pg, monkeypatch):
    with pg() as conn:
        conn.execute(
            "INSERT INTO execution_fills(account_scope,symbol,trade_id,order_id,config_id,timestamp_ms,payload) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s), (%s,%s,%s,%s,%s,%s,%s)",
            (
                'scope-1', 'BTC/USDT:USDT', 't1', 'o1', 'cfg-1', 1000,
                json.dumps({'side': 'buy', 'amount': 1.0, 'price': 100.0, 'realized_pnl': 0.0,
                            'fee': {'cost': 0.1, 'currency': 'USDT'}}),
                'scope-1', 'BTC/USDT:USDT', 't2', 'o2', 'cfg-1', 2000,
                json.dumps({'side': 'sell', 'amount': 1.0, 'price': 110.0, 'realized_pnl': 10.0,
                            'fee': {'cost': 0.1, 'currency': 'USDT'}}),
            ),
        )
        conn.execute(
            "INSERT INTO execution_order_links(account_scope,symbol,order_id,config_id,role,payload) "
            "VALUES (%s,%s,%s,%s,%s,%s), (%s,%s,%s,%s,%s,%s)",
            (
                'scope-1', 'BTC/USDT:USDT', 'o1', 'cfg-1', 'entry',
                json.dumps({'side': 'LONG', 'role': 'entry', 'source': 'agent'}),
                'scope-1', 'BTC/USDT:USDT', 'o2', 'cfg-1', 'take_profit',
                json.dumps({'side': 'LONG', 'role': 'take_profit', 'source': 'agent'}),
            ),
        )
        conn.commit()

    monkeypatch.setattr(execution_cycles, 'bounded_text', Mock(side_effect=AssertionError('should inline ordinary rows')))
    monkeypatch.setattr(execution_cycles, '_protection', Mock(side_effect=AssertionError('should skip protection scan')))

    rebuilt = execution_cycles.reconstruct_cycles(
        'cfg-1', 0, 5000, 'scope-1', 'BTC/USDT:USDT', include_protection=False,
    )
    assert rebuilt['scan_complete'] is True
    assert len(rebuilt['completed']) == 1
    assert rebuilt['completed'][0]['realized_pnl_before_fees'] == 10.0
    assert rebuilt['completed'][0]['protection_history'] == []


def test_reconstruct_cycles_falls_back_to_bounded_text_for_large_payload(pg):
    large_note = 'x' * 70000
    with pg() as conn:
        conn.execute(
            "INSERT INTO execution_fills(account_scope,symbol,trade_id,order_id,config_id,timestamp_ms,payload) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s), (%s,%s,%s,%s,%s,%s,%s)",
            (
                'scope-2', 'ETH/USDT:USDT', 't1', 'o1', 'cfg-2', 1000,
                json.dumps({'side': 'buy', 'amount': 1.0, 'price': 100.0, 'realized_pnl': 0.0,
                            'fee': {'cost': 0.1, 'currency': 'USDT'}, 'note': large_note}),
                'scope-2', 'ETH/USDT:USDT', 't2', 'o2', 'cfg-2', 2000,
                json.dumps({'side': 'sell', 'amount': 1.0, 'price': 105.0, 'realized_pnl': 5.0,
                            'fee': {'cost': 0.1, 'currency': 'USDT'}}),
            ),
        )
        conn.execute(
            "INSERT INTO execution_order_links(account_scope,symbol,order_id,config_id,role,payload) "
            "VALUES (%s,%s,%s,%s,%s,%s), (%s,%s,%s,%s,%s,%s)",
            (
                'scope-2', 'ETH/USDT:USDT', 'o1', 'cfg-2', 'entry',
                json.dumps({'side': 'LONG', 'role': 'entry', 'source': 'agent'}),
                'scope-2', 'ETH/USDT:USDT', 'o2', 'cfg-2', 'take_profit',
                json.dumps({'side': 'LONG', 'role': 'take_profit', 'source': 'agent'}),
            ),
        )
        conn.commit()

    rebuilt = execution_cycles.reconstruct_cycles(
        'cfg-2', 0, 5000, 'scope-2', 'ETH/USDT:USDT', include_protection=False,
    )
    assert rebuilt['scan_complete'] is True
    assert len(rebuilt['completed']) == 1
    assert rebuilt['completed'][0]['realized_pnl_before_fees'] == 5.0


def test_spot_symbol_order_limits_and_validation_with_notional_filter():
    exchange = SimpleNamespace(
        markets={
            'BTC/USDT': {
                'symbol': 'BTC/USDT',
                'base': 'BTC',
                'quote': 'USDT',
                'limits': {'amount': {'min': 0.0001, 'max': 100.0}, 'cost': {'min': None}},
                'info': {'filters': [{'filterType': 'NOTIONAL', 'minNotional': '5.0'}]},
            },
            'ETH/USDT': {
                'symbol': 'ETH/USDT',
                'base': 'ETH',
                'quote': 'USDT',
                'limits': {'amount': {'min': 0.001}, 'cost': {'min': 10.0}},
            },
        },
        amount_to_precision=lambda _sym, v: str(v),
        price_to_precision=lambda _sym, v: str(v),
    )
    btc = spot_symbol_order_limits(exchange, 'BTC/USDT')
    assert btc['available'] is True
    assert btc['min_amount'] == 0.0001
    assert btc['min_cost'] == 5.0

    text = format_spot_order_limits_text(exchange, ['BTC/USDT', 'ETH/USDT'])
    assert 'BTC/USDT（最小数量 0.0001 BTC，最小金额 5 USDT）' in text
    assert 'ETH/USDT（最小数量 0.001 ETH，最小金额 10 USDT）' in text

    with pytest.raises(ValueError, match='最小下单量'):
        validate_spot_buy_limits(exchange, 'BTC/USDT', 0.00005, 100000)

    with pytest.raises(ValueError, match='最小下单金额'):
        validate_spot_buy_limits(exchange, 'BTC/USDT', 0.0001, 30000)  # cost = 3 < 5

    validate_spot_buy_limits(exchange, 'BTC/USDT', 0.0001, 60000)  # cost = 6 >= 5


def test_open_position_spot_dca_rejects_below_min_and_releases_budget(financial_pg, monkeypatch):
    cfg = {
        'config_id': 'spot-min',
        'mode': 'SPOT_DCA',
        'market_type': 'spot',
        'symbol': 'BTC/USDT',
        'symbols': ['BTC/USDT'],
        'enabled': True,
        'dca_amount': 50,
        'dca_budget': 500,
        'model': 'offline',
    }
    exchange = SimpleNamespace(
        id='binance',
        options={'defaultType': 'spot'},
        markets={
            'BTC/USDT': {
                'symbol': 'BTC/USDT',
                'base': 'BTC',
                'quote': 'USDT',
                'limits': {'amount': {'min': 0.0001}, 'cost': {'min': 5.0}},
            }
        },
        amount_to_precision=lambda _sym, v: str(v),
        price_to_precision=lambda _sym, v: str(v),
        create_order=Mock(side_effect=AssertionError('must reject before create_order')),
    )
    mt = SimpleNamespace(
        config_id='spot-min',
        exchange=exchange,
        get_account_status=lambda symbol, **kwargs: {'available_balance': 200.0, 'real_open_orders': []},
    )
    monkeypatch.setattr('backend.config.config.get_config_by_id', lambda _: cfg)
    monkeypatch.setattr('backend.agent.agent_tools.MarketTool', lambda **kwargs: mt)

    ensure_spot_budget_cycle('spot-min', cfg, 'cycle-min-1')
    token = current_spot_cycle_id.set('cycle-min-1')
    try:
        raw = open_position_spot_dca.func(
            [OpenOrderSpotDCA(action='BUY_LIMIT', amount=0.0001, entry_price=40000, reason='too small')],
            'spot-min',
            'BTC/USDT',
        )
    finally:
        current_spot_cycle_id.reset(token)

    parsed = json.loads(raw)
    assert parsed['status'] == 'failed'
    assert '最小下单金额' in parsed['error']
    budget = spot_budget_status('spot-min', cfg, 'cycle-min-1')
    assert budget['period_spent'] == 0
    assert budget['period_remaining'] == 50


def test_indicator_stop_buffer_key_levels_and_deduplicated_fvg():
    times = pd.date_range('2026-12-01 00:00Z', periods=60, freq='1h')
    closes = 100.0 + np.sin(np.arange(60) * 0.2) * 2.0
    df = pd.DataFrame({
        'time': times,
        'open': closes - 0.5,
        'high': closes + 1.5,
        'low': closes - 1.5,
        'close': closes,
        'volume': np.full(60, 100.0),
    })
    emas = calc_emas(df['close'], (20, 50, 100, 200))
    rsi = calc_rsi(df['close'], 14)
    atr = calc_atr(df, 14)
    _, _, hist = calc_macd(df['close'])
    ctx = build_agent_indicator_context(df, emas, rsi, atr, hist)
    assert ctx['volatility']['atr_1_5x'] > 0
    assert ctx['volatility']['atr_2_0x'] > ctx['volatility']['atr_1_5x']
    assert 'range_24h' in ctx['key_levels']
    assert 'prev_day' in ctx['key_levels']

    formatted = format_market_data_to_text({
        'current_price': float(closes[-1]),
        'atr_base': float(atr.iloc[-1]),
        'sentiment': {'funding_rate': 0.0001, 'oi_change': {'1h_pct': 1.5, '4h_pct': -2.0}},
        'technical_indicators': {
            '1h': {
                'price': float(closes[-1]),
                'atr': float(atr.iloc[-1]),
                'trend': {'adx': 22.0, 'di_plus': 20.0, 'di_minus': 15.0},
                'decision_context': ctx,
                'ema': {'ema_20': 100, 'ema_50': 99, 'ema_100': 98, 'ema_200': None},
                'rsi_analysis': {'rsi': 52.0},
                'macd': {'diff': 0.2, 'hist': 0.1, 'momentum': 'hist扩大'},
                'bollinger': {'up': 103, 'low': 97, 'width': 0.06, 'percent_b': 0.5, 'width_percentile_120': 40.0},
                'volume_analysis': {'ratio': 1.1},
                'smc': {'fvg': [{'bias': 'bullish', 'low': 98, 'high': 99}]},
                'liquidity_sweep_ifvg': {
                    'latest_sweep': {'direction': 'bullish', 'level': 97.5},
                    'active_fvg': [{'bias': 'bullish', 'low': 98, 'high': 99}],
                    'inverse_fvg': [{'bias': 'bearish', 'low': 101, 'high': 102}],
                },
            }
        },
    })
    assert '[Stop-Loss Buffer & Key Levels]' in formatted
    assert 'ATR Stop Reference (1h):' in formatted
    assert '24h Range:' in formatted
    assert 'Prev Day (UTC): PDH=' in formatted
    assert 'OI Δ1h/4h: +1.50% / -2.00%' in formatted
    assert '100=98' not in formatted
    assert 'Δ3=' not in formatted
    assert formatted.count('FVG=FVG:') == 1
    assert 'Liquidity/IFVG: Sweep=bullish sweep @ 97.5 | IFVG=IFVG:bearish[101~102]' in formatted
