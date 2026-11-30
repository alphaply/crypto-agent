"""Tests for real-mode cycle separation, manual position overrides, fill claiming, and task stats sync."""
from __future__ import annotations

from datetime import datetime, timezone
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend import database
from backend.app.api.history import router as history_router
from backend.app.core.deps import get_current_user
from backend.app.services import position_history_service as service
from backend.utils import task_performance
from backend.utils.position_history import build_positions

NOW = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)
END = int(NOW.timestamp() * 1000)


def test_build_positions_separates_cycles_after_external_unattributed_close():
    events = [
        dict(
            event_id='trade:t1', trade_id='t1', order_id='o1', symbol='ETH/USDT:USDT',
            side='SHORT', kind='entry', timestamp_ms=END - 6 * 3600_000, sequence=0,
            quantity=1.0, price=3000.0, pnl=0.0, fees=[dict(cost=0.5, currency='USDT')],
            source='execution_fills', reason='first short', issues=[], is_fill=True, unattributed=False,
        ),
        dict(
            event_id='trade:t2', trade_id='t2', order_id='o2', symbol='ETH/USDT:USDT',
            side='SHORT', kind='exit', timestamp_ms=END - 5 * 3600_000, sequence=1,
            quantity=1.0, price=2950.0, pnl=50.0, fees=[dict(cost=0.5, currency='USDT')],
            source='execution_fills_external', reason=None, issues=['foreign_activity'],
            is_fill=True, unattributed=True,
        ),
        dict(
            event_id='trade:t3', trade_id='t3', order_id='o3', symbol='ETH/USDT:USDT',
            side='SHORT', kind='entry', timestamp_ms=END - 2 * 3600_000, sequence=2,
            quantity=1.0, price=2980.0, pnl=0.0, fees=[dict(cost=0.5, currency='USDT')],
            source='execution_fills', reason='second short', issues=[], is_fill=True, unattributed=False,
        ),
        dict(
            event_id='trade:t4', trade_id='t4', order_id='o4', symbol='ETH/USDT:USDT',
            side='SHORT', kind='exit', timestamp_ms=END - 1 * 3600_000, sequence=3,
            quantity=1.0, price=3010.0, pnl=-30.0, fees=[dict(cost=0.6, currency='USDT')],
            source='execution_fills', reason='stop loss', issues=[], is_fill=True, unattributed=False,
        ),
    ]
    positions = build_positions('task-1', 'REAL', 'scope-1', events, now_ms=END)
    assert len(positions) == 2

    latest, earlier = positions[0], positions[1]
    assert latest['status'] == 'closed'
    assert latest['complete'] is True
    assert latest['realized_pnl_before_fees'] == pytest.approx(-30.0)
    assert latest['realized_net_pnl'] == pytest.approx(-31.1)
    assert latest['unattributed_trade_ids'] == []

    assert earlier['status'] == 'unconfirmed'
    assert earlier['closed_at'] is None
    assert earlier['unattributed_trade_ids'] == ['t2']


def test_real_events_fetches_unattributed_exit_fill_and_syncs_task_stats(pg, monkeypatch):
    cfg = {'mode': 'REAL', 'symbol': 'ETH/USDT:USDT'}
    monkeypatch.setattr(service.config, 'get_config_by_id', lambda cid: cfg if cid == 'task-1' else None)
    monkeypatch.setattr(task_performance.config, 'get_config_by_id', lambda cid: cfg if cid == 'task-1' else None)
    monkeypatch.setattr('backend.utils.trade_evidence.configured_account_scope', lambda _: 'scope-1')

    def insert_fill(conn, tid, oid, cid, ts, side, pos_side, price, amount, pnl, fee):
        payload = {
            'id': tid, 'timestamp': ts, 'side': side, 'price': price, 'amount': amount,
            'base_amount': amount, 'position_side': pos_side, 'realized_pnl': pnl,
            'fee': {'cost': fee, 'currency': 'USDT'}, 'fees': [{'cost': fee, 'currency': 'USDT'}],
        }
        conn.execute(
            '''INSERT INTO execution_fills(account_scope,symbol,trade_id,order_id,config_id,timestamp_ms,payload)
               VALUES('scope-1','ETH/USDT:USDT',%s,%s,%s,%s,%s)''',
            (tid, oid, cid, ts, json.dumps(payload)),
        )

    def insert_link(conn, oid, cid, role):
        conn.execute(
            '''INSERT INTO execution_order_links(account_scope,symbol,order_id,config_id,role,payload)
               VALUES('scope-1','ETH/USDT:USDT',%s,%s,%s,%s)''',
            (oid, cid, role, json.dumps({'side': 'SHORT', 'exchange_channel': 'regular'})),
        )

    with pg() as conn:
        # Short #1: entry owned, exit unattributed (config_id IS NULL)
        insert_fill(conn, 't1', 'o1', 'task-1', END - 6 * 3600_000, 'sell', 'SHORT', 3000.0, 1.0, 0.0, 0.5)
        insert_link(conn, 'o1', 'task-1', 'entry')
        insert_fill(conn, 't2', 'o2', None, END - 5 * 3600_000, 'buy', 'SHORT', 2950.0, 1.0, 50.0, 0.5)
        # Short #2: entry owned, stop-loss exit owned
        insert_fill(conn, 't3', 'o3', 'task-1', END - 2 * 3600_000, 'sell', 'SHORT', 2980.0, 1.0, 0.0, 0.5)
        insert_link(conn, 'o3', 'task-1', 'entry')
        insert_fill(conn, 't4', 'o4', 'task-1', END - 1 * 3600_000, 'buy', 'SHORT', 3010.0, 1.0, -30.0, 0.6)
        insert_link(conn, 'o4', 'task-1', 'stop_loss')
        conn.commit()

    data = service.read_position_history('task-1', cfg=cfg, now=NOW)
    assert len(data['positions']) == 2
    assert data['positions'][0]['status'] == 'closed'
    assert data['positions'][0]['realized_net_pnl'] == pytest.approx(-31.1)
    assert data['positions'][1]['status'] == 'unconfirmed'
    assert data['positions'][1]['unattributed_trade_ids'] == ['t2']

    app = FastAPI()
    app.include_router(history_router)
    app.dependency_overrides[get_current_user] = lambda: {'sub': 'admin'}

    with TestClient(app) as client:
        # 1. Claim the unattributed fill for Short #1
        unconfirmed_id = data['positions'][1]['position_id']
        claim_res = client.post(f'/api/history/positions/{unconfirmed_id}/claim-fills?config_id=task-1')
        assert claim_res.status_code == 200
        assert claim_res.json()['claimed_count'] == 1

        after_claim = service.read_position_history('task-1', cfg=cfg, now=NOW)
        assert len(after_claim['positions']) == 2
        assert all(p['status'] == 'closed' for p in after_claim['positions'])
        assert after_claim['positions'][1]['realized_net_pnl'] == pytest.approx(49.0)

        # 2. Manually create a missing SHORT position
        create_res = client.post('/api/history/positions', json={
            'config_id': 'task-1',
            'symbol': 'ETH/USDT:USDT',
            'side': 'SHORT',
            'status': 'closed',
            'opened_at': datetime.fromtimestamp((END - 10 * 3600_000) / 1000, timezone.utc).isoformat(),
            'closed_at': datetime.fromtimestamp((END - 9 * 3600_000) / 1000, timezone.utc).isoformat(),
            'entered_quantity': 0.5,
            'remaining_quantity': 0.0,
            'realized_pnl_before_fees': 10.0,
            'fees_by_currency': {'USDT': 0.4},
            'currency': 'USDT',
            'note': '补录缺失空单',
        })
        assert create_res.status_code == 200
        manual_pos = create_res.json()['position']
        assert manual_pos['manual_override'] is True
        assert manual_pos['realized_net_pnl'] == pytest.approx(9.6)

        # Task statistics reflect the newly claimed fill + manual position
        stats = task_performance.task_performance('task-1', now=NOW, cfg=cfg)
        assert stats['seven_days']['open_count'] == 3
        assert stats['seven_days']['short_count'] == 3
        assert stats['seven_days']['realized_pnl_before_fees'] == pytest.approx(30.0)
        assert stats['seven_days']['fees_by_currency']['USDT'] == pytest.approx(2.5)
        assert stats['seven_days']['realized_pnl_after_fees'] == pytest.approx(27.5)

        # 3. Edit an existing position
        latest_id = after_claim['positions'][0]['position_id']
        edit_res = client.put(f'/api/history/positions/{latest_id}', json={
            'config_id': 'task-1',
            'override_type': 'edit',
            'realized_pnl_before_fees': -20.0,
            'fees_by_currency': {'USDT': 1.0},
            'status': 'closed',
            'note': '校准止损净额',
        })
        assert edit_res.status_code == 200
        assert edit_res.json()['position']['realized_net_pnl'] == pytest.approx(-21.0)

        # 4. Restore automatic calculation & delete manual position
        assert client.delete(f'/api/history/positions/{latest_id}?config_id=task-1').status_code == 200
        assert client.delete(f"/api/history/positions/{manual_pos['position_id']}?config_id=task-1").status_code == 200

        restored = task_performance.task_performance('task-1', now=NOW, cfg=cfg)
        assert restored['seven_days']['open_count'] == 2
        assert restored['seven_days']['realized_pnl_after_fees'] == pytest.approx(17.9)
