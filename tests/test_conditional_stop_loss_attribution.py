"""Tests for conditional stop-loss child fill attribution and whole-position protect receipts."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace

import pytest

from backend.app.services import position_history_service
from backend.utils import execution_ledger
from backend.utils.exit_orders import extract_conditional_execution_order_id
from backend.utils.independent_exits import IndependentExits
from backend.utils.position_protection import PositionProtection


def test_extract_conditional_execution_order_id():
    assert extract_conditional_execution_order_id({'info': {'actualOrderId': '98765'}}, 'binanceusdm') == '98765'
    assert extract_conditional_execution_order_id({'info': {'actualOrderId': '0'}}, 'binanceusdm') is None
    assert extract_conditional_execution_order_id({'info': {'actualOrderId': '-1'}}, 'binanceusdm') is None
    assert extract_conditional_execution_order_id({'info': {'actualOrderId': ''}}, 'binanceusdm') is None
    assert extract_conditional_execution_order_id({'info': {'ordId': 'okx-child'}}, 'okx') == 'okx-child'
    assert extract_conditional_execution_order_id({'info': {'ordId': '', 'ordIdList': ['', 'okx-list-child']}}, 'okx') == 'okx-list-child'
    assert extract_conditional_execution_order_id({'info': {'ordIdList': ['okx-ignored-non-okx']}}, 'binanceusdm') is None


def test_position_protection_query_waits_for_actual_order_id_and_captures_okx_list(monkeypatch):
    monkeypatch.setattr('backend.utils.position_protection.PositionProtection._save', lambda self, plan: None)
    service = PositionProtection.__new__(PositionProtection)
    service.ex = SimpleNamespace(id='binanceusdm')

    # Triggered on exchange, but actualOrderId is still empty -> must stay open & raise
    record = {'id': 'algo-1', 'kind': 'sl', 'status': 'open', 'filled': 0.0}
    service.ex.fetch_order = lambda oid, symbol, params=None: {
        'id': 'algo-1',
        'status': 'closed',
        'filled': 0.0,
        'info': {'algoStatus': 'TRIGGERED', 'actualOrderId': ''},
    }
    with pytest.raises(RuntimeError, match='execution order identity is unverified'):
        service._query(record, 'BTC/USDT:USDT', trigger=True)
    assert record['status'] == 'open'
    assert record['triggered'] is True
    assert record['fill_pending'] is True

    # OKX returns child ID via ordIdList
    service.ex = SimpleNamespace(id='okx')
    okx_record = {'id': 'algo-2', 'kind': 'sl', 'status': 'open', 'filled': 0.0}
    service.ex.fetch_order = lambda oid, symbol, params=None: {
        'id': 'algo-2',
        'status': 'closed',
        'filled': 1.0,
        'info': {'state': 'effective', 'ordId': '', 'ordIdList': ['child-okx-99']},
    }
    service._query(okx_record, 'BTC/USDT:USDT', trigger=True)
    assert okx_record['execution_order_id'] == 'child-okx-99'
    assert okx_record['status'] == 'closed'


def test_independent_exits_close_all_uses_filled_when_exchange_amount_is_zero():
    service = IndependentExits.__new__(IndependentExits)
    service.ex = SimpleNamespace(
        id='binanceusdm',
        fetch_order=lambda oid, symbol, params=None: {
            'id': oid,
            'status': 'closed',
            'amount': 0.0,
            'filled': 0.5,
            'info': {'status': 'FILLED'},
        },
    )
    service._market = lambda symbol: {'symbol': symbol, 'contractSize': 1.0}

    record = {
        'id': 'algo-parent',
        'execution_order_id': 'child-1',
        'order_type': 'stop_market',
        'quantity_mode': 'all',
        'status': 'open',
        'filled': 0.0,
    }
    service._query(record, 'BTC/USDT:USDT')
    assert record['execution_amount'] == 0.5
    assert record['resolved_amount'] == 0.5


def test_reconcile_conditional_children_recovers_unconfirmed_stop_loss(pg, monkeypatch):
    cfg_id = 'cfg-sl-backfill'
    symbol = 'BTC/USDT:USDT'
    scope = 'scope-sl-backfill'
    opened_ms = 1_760_000_000_000
    closed_ms = opened_ms + 3_600_000
    now = datetime.fromtimestamp((closed_ms + 60_000) / 1000, tz=timezone.utc)

    monkeypatch.setattr('backend.utils.trade_evidence.configured_account_scope', lambda cid: scope if cid == cfg_id else 'other')

    # 1. Seed entry fill (attributed) + triggered stop-loss child fill (unattributed, config_id=NULL)
    # and an algo stop_loss link that only knows the algo parent ID.
    with pg() as conn:
        execution_ledger.register_order(scope, symbol, 'entry-1', cfg_id, 'entry', side='LONG', episode_id='ep-1')
        execution_ledger.register_order(
            scope, symbol, 'algo:9001', cfg_id, 'stop_loss',
            side='LONG', episode_id='ep-1', trigger_price=95.0, exchange_channel='algo',
        )
        conn.execute(
            '''INSERT INTO execution_fills(account_scope,symbol,trade_id,order_id,config_id,timestamp_ms,payload)
            VALUES(%s,%s,%s,%s,%s,%s,%s)''',
            (scope, symbol, 't-entry', 'entry-1', cfg_id, opened_ms, json.dumps({
                'id': 't-entry', 'timestamp': opened_ms, 'side': 'buy', 'price': 100.0,
                'amount': 2.0, 'base_amount': 2.0, 'position_side': 'LONG',
                'realized_pnl': 0.0, 'fee': {'cost': 0.1, 'currency': 'USDT'},
            })),
        )
        conn.execute(
            '''INSERT INTO execution_fills(account_scope,symbol,trade_id,order_id,config_id,timestamp_ms,payload)
            VALUES(%s,%s,%s,%s,%s,%s,%s)''',
            (scope, symbol, 't-sl', '9002', None, closed_ms, json.dumps({
                'id': 't-sl', 'timestamp': closed_ms, 'side': 'sell', 'price': 95.0,
                'amount': 2.0, 'base_amount': 2.0, 'position_side': 'LONG',
                'realized_pnl': -10.0, 'fee': {'cost': 0.1, 'currency': 'USDT'},
            })),
        )
        conn.execute(
            '''INSERT INTO execution_sync(account_scope,symbol,payload) VALUES(%s,%s,%s)''',
            (scope, symbol, json.dumps({'covered_intervals': [[0, closed_ms + 120_000]]})),
        )
        conn.commit()

    # Before backfill: position history is unconfirmed with no closed_at.
    before = position_history_service.read_position_history(
        cfg_id, cfg={'mode': 'REAL', 'symbol': symbol}, now=now,
    )
    assert len(before['positions']) == 1
    assert before['positions'][0]['status'] == 'unconfirmed'
    assert before['positions'][0]['closed_at'] is None

    # 2. Run reconcile_conditional_children against mock exchange returning actualOrderId='9002'.
    fake_ex = SimpleNamespace(
        id='binanceusdm',
        apiKey='test-key',
        options={'defaultType': 'swap'},
        markets={symbol: {'symbol': symbol, 'contract': True, 'swap': True, 'linear': True, 'contractSize': 1.0}},
        market=lambda s: {'symbol': symbol, 'contract': True, 'swap': True, 'linear': True, 'contractSize': 1.0},
        fetch_order=lambda oid, sym, params=None: {
            'id': oid,
            'status': 'closed',
            'info': {'algoId': oid, 'algoStatus': 'FINISHED', 'actualOrderId': '9002'},
        },
    )
    monkeypatch.setattr(execution_ledger, 'account_scope', lambda ex, cid: scope)
    ledger = execution_ledger.ExecutionLedger(fake_ex, cfg_id, symbol)
    resolved = ledger.reconcile_conditional_children()
    assert resolved == 1

    # Calling again short-circuits with zero exchange calls because no NULL fills remain.
    fake_ex.fetch_order = lambda *a, **kw: (_ for _ in ()).throw(AssertionError('Should not query exchange'))
    assert ledger.reconcile_conditional_children() == 0

    # After backfill: position history is closed with exact closed_at and realized_net_pnl.
    after = position_history_service.read_position_history(
        cfg_id, cfg={'mode': 'REAL', 'symbol': symbol}, now=now,
    )
    assert len(after['positions']) == 1
    pos = after['positions'][0]
    assert pos['status'] == 'closed'
    assert pos['closed_at'] is not None
    assert pos['realized_pnl_before_fees'] == pytest.approx(-10.0)
    assert pos['realized_net_pnl'] == pytest.approx(-10.2)
    assert pos['issues'] == []


def test_unified_dispatch_protect_receipt_always_includes_quantity_mode_all(monkeypatch):
    from backend.agent import unified_dispatch
    from backend.agent.trading_contracts import UnifiedProtectAction
    from backend.utils import trade_operations

    class FakeConn:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, *args, **kwargs):
            return SimpleNamespace(fetchone=lambda: None)
        def commit(self):
            pass

    class FakeProtection:
        def __init__(self, mt):
            self.account_scope = 'scope-1'
            self.ex = SimpleNamespace(
                id='binanceusdm',
                market=lambda s: {'symbol': s, 'contractSize': 1.0},
                load_markets=lambda: None,
            )
        def _market(self, symbol):
            return {'symbol': symbol, 'contractSize': 1.0}
        def _load(self, symbol, side):
            return {'revision': 1}
        def adjust(self, symbol, side, sl=None, tp=None, expected_revision=None):
            return {
                'state': 'ACTIVE',
                'stop_loss': sl,
                'take_profit': tp,
                'legs': [{'id': 'algo-1', 'status': 'open', 'acknowledgement': {'filled': 0}}],
            }

    monkeypatch.setattr('backend.database.get_db_conn', lambda: FakeConn())
    monkeypatch.setattr('backend.utils.position_protection.PositionProtection', FakeProtection)

    token = trade_operations.financial_ack_only.set(False)
    try:
        mt = SimpleNamespace(
            config_id='cfg-1',
            symbol='BTC/USDT:USDT',
            exchange=SimpleNamespace(id='binanceusdm', market=lambda s: {'symbol': s, 'contractSize': 1.0}, load_markets=lambda: None),
        )
        action = UnifiedProtectAction(action='protect', symbol='BTC/USDT:USDT', side='LONG', stop_loss=90.0, reason='stop')
        result = unified_dispatch._attached_real(action, 'cfg-1', 'BTC/USDT:USDT', {}, 'op-1', mt)
        assert result['quantity_mode'] == 'all'
        assert result['status'] == 'completed'
    finally:
        trade_operations.financial_ack_only.reset(token)


def test_reconcile_conditional_children_unit_without_pg(monkeypatch):
    """Verify reconcile_conditional_children logic in-memory when TEST_POSTGRES_URL is absent."""
    links = {
        'algo:9001': {
            'storage_id': 10,
            'order_id': 'algo:9001',
            'role': 'stop_loss',
            'payload': json.dumps({'side': 'LONG', 'episode_id': 'ep-1', 'trigger_price': 95.0}),
        },
        'algo:8001': {
            'storage_id': 9,
            'order_id': 'algo:8001',
            'role': 'take_profit',
            'payload': json.dumps({'side': 'LONG', 'episode_id': 'ep-0', 'resolved_execution_order_id': '8002'}),
        },
    }
    registered = []
    has_unattributed = [True]

    class FakeConn:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, sql, params=None):
            if 'FROM execution_fills WHERE account_scope' in sql:
                return SimpleNamespace(fetchone=lambda: (1,) if has_unattributed[0] else None)
            if 'FROM execution_order_links l' in sql:
                return SimpleNamespace(fetchall=lambda: [links['algo:9001'], links['algo:8001']])
            if 'UPDATE execution_order_links SET payload' in sql:
                payload, _scope, _sym, oid = params
                links[oid]['payload'] = payload
                return SimpleNamespace(rowcount=1)
            raise AssertionError(f'Unexpected SQL: {sql}')
        def commit(self):
            pass

    monkeypatch.setattr(execution_ledger, 'get_db_conn', lambda: FakeConn())
    monkeypatch.setattr(execution_ledger, 'lock_scope', lambda *a, **kw: None)
    monkeypatch.setattr(
        execution_ledger,
        'register_order',
        lambda scope, symbol, oid, cid, role, **meta: (
            registered.append((scope, symbol, oid, cid, role, meta)),
            has_unattributed.__setitem__(0, False),
        ),
    )

    ledger = execution_ledger.ExecutionLedger.__new__(execution_ledger.ExecutionLedger)
    ledger.scope = 'scope-1'
    ledger.symbol = 'BTC/USDT:USDT'
    ledger.config_id = 'cfg-1'
    calls = []
    ledger.exchange = SimpleNamespace(
        id='binanceusdm',
        fetch_order=lambda oid, sym, params=None: (
            calls.append((oid, sym, params)),
            {'id': oid, 'status': 'closed', 'info': {'algoId': oid, 'algoStatus': 'FINISHED', 'actualOrderId': '9002'}},
        )[1],
    )

    assert ledger.reconcile_conditional_children() == 1
    assert calls == [('9001', 'BTC/USDT:USDT', {'trigger': True})]
    assert len(registered) == 1
    assert registered[0][2] == '9002'
    assert registered[0][4] == 'stop_loss'
    assert registered[0][5]['parent_algo_id'] == '9001'
    assert json.loads(links['algo:9001']['payload'])['resolved_execution_order_id'] == '9002'

    # Short-circuits with zero exchange calls once unattributed fills are gone
    assert ledger.reconcile_conditional_children() == 0
    assert len(calls) == 1


def test_fetch_conditional_order_falls_back_to_okx_and_binance_history():
    import ccxt
    from backend.utils.exit_orders import (
        extract_conditional_execution_order_ids,
        fetch_conditional_order,
    )

    # 1. OKX returns OrderNotFound (51603) on /trade/order-algo after trigger; falls back to algo history
    okx_hist_calls = []

    def okx_fetch_order(oid, sym, params=None):
        raise ccxt.OrderNotFound('51603 Order does not exist')

    def okx_fetch_closed(sym, params=None):
        okx_hist_calls.append(params)
        if params.get('ordType') == 'conditional':
            return [{
                'id': 'okx-algo-1',
                'status': 'closed',
                'info': {'algoId': 'okx-algo-1', 'state': 'effective', 'ordId': '', 'ordIdList': ['child-a', 'child-b']},
            }]
        return []

    okx_ex = SimpleNamespace(
        id='okx',
        fetch_order=okx_fetch_order,
        fetch_closed_orders=okx_fetch_closed,
        fetch_canceled_orders=lambda *a, **kw: [],
    )
    okx_order = fetch_conditional_order(okx_ex, 'okx-algo-1', 'BTC/USDT:USDT')
    assert okx_order is not None
    assert extract_conditional_execution_order_ids(okx_order, 'okx') == ['child-a', 'child-b']
    assert okx_hist_calls == [{'trigger': True, 'ordType': 'conditional', 'algoId': 'okx-algo-1'}]

    # 2. Binance returns OrderNotFound (-2013) on /fapi/v1/algoOrder; falls back to /fapi/v1/allAlgoOrders
    bn_hist_calls = []
    bn_ex = SimpleNamespace(
        id='binanceusdm',
        fetch_order=lambda oid, sym, params=None: (_ for _ in ()).throw(ccxt.OrderNotFound('-2013')),
        fetch_orders=lambda sym, limit=None, params=None: (
            bn_hist_calls.append((sym, limit, params)),
            [{'id': 'bn-algo-9', 'status': 'closed', 'info': {'algoId': 'bn-algo-9', 'algoStatus': 'FINISHED', 'actualOrderId': '99002'}}],
        )[1],
    )
    bn_order = fetch_conditional_order(bn_ex, 'bn-algo-9', 'BTC/USDT:USDT')
    assert bn_order is not None
    assert extract_conditional_execution_order_ids(bn_order, 'binanceusdm') == ['99002']
    assert bn_hist_calls == [('BTC/USDT:USDT', 50, {'trigger': True, 'algoId': 'bn-algo-9'})]


def test_reconcile_conditional_children_bypasses_300s_cooldown_on_new_fill_and_okx_history(monkeypatch):
    import time
    import ccxt

    now = time.time()
    # Link was checked 30s ago (< 300s idle cooldown), but a brand-new unattributed fill arrived 10s ago.
    links = {
        'algo:okx-sl-1': {
            'storage_id': 20,
            'order_id': 'algo:okx-sl-1',
            'role': 'stop_loss',
            'payload': json.dumps({
                'side': 'LONG',
                'episode_id': 'ep-2',
                'trigger_price': 90.0,
                'child_check_at': now - 30,
            }),
        },
    }
    registered = []
    latest_unattributed_ms = int((now - 10) * 1000)

    class FakeConn:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, sql, params=None):
            if 'SELECT MAX(timestamp_ms) FROM execution_fills' in sql:
                return SimpleNamespace(fetchone=lambda: (latest_unattributed_ms,))
            if 'FROM execution_order_links l' in sql:
                return SimpleNamespace(fetchall=lambda: [links['algo:okx-sl-1']])
            if 'UPDATE execution_order_links SET payload' in sql:
                payload, _scope, _sym, oid = params
                links[oid]['payload'] = payload
                return SimpleNamespace(rowcount=1)
            raise AssertionError(f'Unexpected SQL: {sql}')
        def commit(self):
            pass

    monkeypatch.setattr(execution_ledger, 'get_db_conn', lambda: FakeConn())
    monkeypatch.setattr(execution_ledger, 'lock_scope', lambda *a, **kw: None)
    monkeypatch.setattr(
        execution_ledger,
        'register_order',
        lambda scope, symbol, oid, cid, role, **meta: registered.append((oid, role, meta)),
    )

    ledger = execution_ledger.ExecutionLedger.__new__(execution_ledger.ExecutionLedger)
    ledger.scope = 'scope-okx'
    ledger.symbol = 'BTC/USDT:USDT'
    ledger.config_id = 'cfg-okx'
    ledger.exchange = SimpleNamespace(
        id='okx',
        fetch_order=lambda oid, sym, params=None: (_ for _ in ()).throw(ccxt.OrderNotFound('51603')),
        fetch_closed_orders=lambda sym, params=None: (
            [{
                'id': 'okx-sl-1',
                'status': 'closed',
                'info': {'algoId': 'okx-sl-1', 'state': 'effective', 'ordId': '', 'ordIdList': ['child-1', 'child-2']},
            }]
            if params.get('ordType') == 'conditional' else []
        ),
        fetch_canceled_orders=lambda *a, **kw: [],
    )

    assert ledger.reconcile_conditional_children(cooldown_seconds=300) == 1
    assert [r[0] for r in registered] == ['child-1', 'child-2']
    saved_meta = json.loads(links['algo:okx-sl-1']['payload'])
    assert saved_meta['resolved_execution_order_id'] == 'child-1'
    assert saved_meta['resolved_execution_order_ids'] == ['child-1', 'child-2']
    assert saved_meta['child_resolution_state'] == 'resolved'


def test_refresh_attached_protect_operation_settled_after_stop_loss_trigger(monkeypatch):
    from backend.agent import unified_dispatch

    plan = {
        'account_scope': 'scope-1',
        'symbol': 'BTC/USDT:USDT',
        'side': 'LONG',
        'revision': 2,
        'record_version': 3,
        'stop_loss': 90.0,
        'take_profit': None,
        'legs': [
            {'id': 'algo-sl-1', 'kind': 'sl', 'trigger_price': 90.0, 'status': 'open'},
        ],
    }

    class FakeConn:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, sql, params=None):
            if 'FROM trade_operation_requests' in sql:
                return SimpleNamespace(fetchone=lambda: (json.dumps({
                    'action': 'protect',
                    'arguments': {'side': 'LONG', 'stop_loss': 90.0},
                }),))
            return SimpleNamespace(fetchone=lambda: None)
        def commit(self):
            pass

    def fake_query(record, symbol, trigger):
        record.update(status='closed', execution_order_id='child-99', filled=0.5)
        return {'id': 'algo-sl-1', 'symbol': symbol, 'status': 'closed', 'filled': None, 'info': {'algoId': 'algo-sl-1', 'actualOrderId': 'child-99'}}

    fake_service = SimpleNamespace(
        account_scope='scope-1',
        config_id='cfg-1',
        _market=lambda s: {'symbol': 'BTC/USDT:USDT', 'contractSize': 1.0},
        _load=lambda sym, side: json.loads(json.dumps(plan)) if side == 'LONG' else None,
        _query=fake_query,
    )

    monkeypatch.setattr('backend.database.get_db_conn', lambda: FakeConn())
    monkeypatch.setattr('backend.utils.position_protection.PositionProtection', lambda mt: fake_service)

    receipt = unified_dispatch._refresh_attached_operation(
        'cfg-1', 'BTC/USDT:USDT', 'op-protect-1', {'status': 'submitted'},
        native_intent={'expected_revision': 1},
        market_tool=SimpleNamespace(config_id='cfg-1'),
    )
    assert receipt['status'] == 'completed'
    assert receipt['order_ids'] == ['algo:algo-sl-1']
