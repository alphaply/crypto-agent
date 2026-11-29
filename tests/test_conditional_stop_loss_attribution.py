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
