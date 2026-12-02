from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import database
from backend.agent.trade_guidance import describe_trade_tool
from backend.agent.unified_trading import unified_schema_for_config
from backend.app.core.deps import get_current_user
from backend.mcp import (
    auth,
    canonical_tools,
    management,
    paper,
    paper_analytics,
    paper_orders,
    store,
)
from test_mcp_paper import create, ledger


def _admin_client():
    app = FastAPI()
    app.include_router(management.router)
    app.dependency_overrides[get_current_user] = lambda: {'username': 'admin'}
    return TestClient(app)


def test_fee_receipts_return_pct_and_guidance(ledger):
    caller, ticker, _ = ledger
    acc = create(caller, 'alice')
    assert acc['return_pct'] == 0.0

    # 1) Swap margin_amount includes entry fee: margin_used + fee == 100
    res = paper_orders.execute_market(
        caller,
        'alice',
        'swap',
        'BTC/USDT:USDT',
        'open_long',
        'open-margin-001',
        margin_amount=100,
        leverage=10,
    )
    fill = res['fill']
    assert fill['fee_rate'] == pytest.approx(0.001)
    assert fill['notional'] == pytest.approx(fill['margin_used'] * 10, rel=1e-6)
    assert fill['margin_used'] + fill['fee'] == pytest.approx(100.0, rel=1e-6)

    # 2) Move price up 10% and inspect snapshot return_pct
    ticker['price'] = ticker['bid'] = ticker['ask'] = 110
    snap = paper.get_account(caller, 'alice')
    expected_pnl = snap['net_equity'] - snap['competition_capital']
    assert snap['return_pct'] == pytest.approx(round(expected_pnl / snap['competition_capital'] * 100.0, 4), rel=1e-4)

    # 3) Close position cleanly
    paper_orders.execute_market(
        caller,
        'alice',
        'swap',
        'BTC/USDT:USDT',
        'close_long',
        'close-margin-001',
        close_all=True,
    )

    # 4) Context & trade guidance expose fee_rules / sizing_rules
    ctx = canonical_tools.context(caller, user_id='alice')
    rules = ctx['account_rules']
    assert 'fee_rules' in rules and '0.1%' in rules['fee_rules']
    assert 'sizing_rules' in rules and 'margin_amount' in rules['sizing_rules']

    guide = describe_trade_tool(
        unified_schema_for_config({'mode': 'PAPER', 'market_type': 'paper'}, engine='paper'),
        paper=True,
    )
    assert 'margin_amount' in guide and 'quote_amount' in guide


def test_analytics_and_telemetry_projection(ledger):
    caller, ticker, _ = ledger
    create(caller, 'u1')
    create(caller, 'u2')

    # Issue a paper key so qqbot is a known active paper namespace
    key = auth.create_api_key('qq-key', ['read', 'trade'], [], key_type='paper', paper_namespace='qqbot')
    assert key['secret']

    # Execute spot + swap trades across two users
    ticker['price'] = ticker['bid'] = ticker['ask'] = 100
    paper_orders.execute_market(
        caller, 'u1', 'swap', 'BTC/USDT:USDT', 'open_long', 'u1-open-001', quote_amount=1000, leverage=5
    )
    ticker['price'] = ticker['bid'] = ticker['ask'] = 120
    paper_orders.execute_market(
        caller, 'u1', 'swap', 'BTC/USDT:USDT', 'close_long', 'u1-close-001', close_all=True
    )

    # Leave an open spot & open swap on u2 to verify open exposure breakdown
    ticker['price'] = ticker['bid'] = ticker['ask'] = 100
    paper_orders.execute_market(
        caller, 'u2', 'swap', 'ETH/USDT:USDT', 'open_short', 'u2-short-001', margin_amount=100, leverage=4
    )
    paper_orders.execute_market(
        caller, 'u2', 'spot', 'SOL/USDT', 'buy', 'u2-spot-001', quote_amount=200
    )

    # Record a few MCP tool calls (ok and error)
    paper_analytics.record_call(caller['paper_namespace'], caller['id'], 'get_market', 'ok', duration_ms=12.4)
    paper_analytics.record_call(caller['paper_namespace'], caller['id'], 'trade', 'ok', user_id='u1', duration_ms=25.6)
    paper_analytics.record_call(caller['paper_namespace'], caller['id'], 'trade', 'error', user_id='u2', duration_ms=5.0, error='bad amount')

    client = _admin_client()
    resp = client.get('/api/mcp/paper/analytics', params={'namespace': 'qqbot', 'period': 'current_cycle'})
    assert resp.status_code == 200
    data = resp.json()
    assert data['success'] is True

    overview = data['overview']
    assert overview['current']['return_pct'] is not None
    assert overview['performance']['fill_count'] == 4
    assert overview['performance']['win_count'] == 1
    assert overview['performance']['closed_count'] == 1

    curve = data['equity_curve']
    assert len(curve) >= 1
    assert curve[-1]['cumulative_fees'] > 0

    activity = data['activity']
    assert activity['total_accounts'] >= 2
    assert activity['active_accounts'] >= 2
    user_ids = {u['user_id'] for u in activity['top_users']}
    assert {'u1', 'u2'} <= user_ids

    calls = data['calls']
    assert calls['total_calls'] >= 3
    assert calls['success_calls'] >= 2
    assert calls['error_calls'] >= 1
    tools_map = {t['tool']: t for t in calls['by_tool']}
    assert 'get_market' in tools_map and 'trade' in tools_map

    symbols = {(s['symbol'], s['market_type']): s for s in data['symbols']}
    btc = symbols[('BTC/USDT:USDT', 'swap')]
    assert btc['fill_count'] == 2
    assert btc['win_count'] == 1
    assert btc['realized_net'] > 0
    eth = symbols[('ETH/USDT:USDT', 'swap')]
    assert eth['open_short_count'] == 1
    assert eth['open_short_notional'] > 0
    sol = symbols[('SOL/USDT', 'spot')]
    assert sol['open_spot_count'] == 1
    assert sol['open_spot_value'] > 0


def test_clear_accounts_scopes_bot_rebuild_and_call_logs(ledger):
    caller, _, _ = ledger
    other_caller = {**caller, 'paper_namespace': 'other'}
    create(caller, 'u1')
    create(other_caller, 'u2')
    auth.create_api_key('qq-key', ['read', 'trade'], [], key_type='paper', paper_namespace='qqbot')

    paper_orders.execute_market(
        caller, 'u1', 'swap', 'BTC/USDT:USDT', 'open_long', 'q-open-001', margin_amount=100, leverage=5
    )
    paper_analytics.record_call(caller['paper_namespace'], caller['id'], 'trade', 'ok', user_id='u1', duration_ms=10.0)

    client = _admin_client()

    # Wrong confirm word rejected
    bad = client.post('/api/mcp/paper/accounts/clear', json={'confirm': 'NOPE'})
    assert bad.status_code == 400

    # Scoped clear removes only 'other'
    scoped = client.post('/api/mcp/paper/accounts/clear', json={'confirm': 'CLEAR', 'namespace': 'other', 'clear_call_logs': False})
    assert scoped.status_code == 200
    assert scoped.json()['cleared_accounts'] == 1
    with pytest.raises(ValueError, match='does not exist'):
        paper.get_account(other_caller, 'u2')
    assert paper.get_account(caller, 'u1')['user_id'] == 'u1'

    # Global clear removes qqbot:u1, rebuilds bot in active qqbot namespace, preserves call logs by default
    full = client.post('/api/mcp/paper/accounts/clear', json={'confirm': 'CLEAR', 'clear_call_logs': False})
    assert full.status_code == 200
    payload = full.json()
    assert payload['cleared_accounts'] >= 1
    assert 'qqbot' in payload['rebuilt_bot_namespaces']
    assert payload['cleared_call_logs'] is False

    with pytest.raises(ValueError, match='does not exist'):
        paper.get_account(caller, 'u1')
    # Bot rebuilt with initial_balance=1000
    bot = paper.get_account(caller, paper.settings()['bot_user_id'])
    assert bot['account_type'] == 'bot'
    assert bot['cash'] == 1000

    # Rules & keys & call logs preserved
    assert paper.settings()['initial_balance'] == 1000
    assert len(auth.admin_keys()) >= 1
    assert paper_analytics.analytics(namespace='qqbot', period='all')['calls']['total_calls'] >= 1

    # Clearing again with clear_call_logs=True empties call logs
    full_wipe = client.post('/api/mcp/paper/accounts/clear', json={'confirm': 'CLEAR', 'clear_call_logs': True})
    assert full_wipe.status_code == 200
    assert full_wipe.json()['cleared_call_logs'] is True
    assert paper_analytics.analytics(namespace='qqbot', period='all')['calls']['total_calls'] == 0


def test_migration_0019_backfills_event_columns(ledger):
    caller, _, _ = ledger
    create(caller, 'hist')
    paper_orders.execute_market(
        caller, 'hist', 'swap', 'BTC/USDT:USDT', 'open_long', 'hist-open-001', quote_amount=500, leverage=5
    )
    with database.get_db_conn() as conn:
        rows = conn.execute(
            "SELECT symbol, market_type, action, notional FROM paper_statistics_events WHERE namespace = %s AND user_id = %s AND is_fill",
            ('qqbot', 'hist'),
        ).fetchall()
        assert rows
        assert rows[0]['symbol'] == 'BTC/USDT:USDT'
        assert rows[0]['market_type'] == 'swap'
        assert rows[0]['action'] == 'open_long'
        assert float(rows[0]['notional']) == pytest.approx(500.0)
