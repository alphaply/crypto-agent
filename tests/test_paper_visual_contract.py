"""Offline, synthetic API scenes. No live market or production user data."""

from copy import deepcopy
import json
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api import public
from backend.app.core.security import create_access_token
from backend.app.services import public_service
from backend.app.services.dashboard_observations import observe
from backend.mcp import management, paper, paper_lifecycle as life, paper_orders, paper_positions, store
from test_dashboard_agent_metrics import dashboard_scene
from test_mcp_paper import create, ledger
from test_paper_interest_bankruptcy import clock


def mixed(ledger, clock):
    caller, ticker, _ = ledger
    for uid in ('01', '02', '03', '04', 'bot:demo'):
        create(caller, uid)
    for uid in ('01', '02', '03'):
        paper.bank(caller, uid, 'borrow', 1000, 'visual-borrow-' + uid)
    for side in ('long', 'short'):
        paper.trade(caller, '01', 'swap', 'BTC', 'open_' + side, 1, 'visual-open-' + side, leverage=10)
    opened = paper.trade(caller, '02', 'swap', 'BTC', 'open_long', 1, 'visual-open-two', leverage=10)
    pid = opened['account']['positions'][0]['resource_id']
    paper_positions.manage(caller, '02', pid, 'visual-add-margin', 'add_margin', amount=10)
    paper.trade(caller, '02', 'spot', 'ETH', 'buy', 1, 'visual-buy-two')
    for uid in ('01', '02'):
        paper_orders.place(
            caller, uid, 'spot', 'BTC', 'buy', 'limit', 'visual-order-' + uid, price=50, quote_amount=50
        )
    for uid in ('02', '03'):
        paper.admin_update('qqbot', uid, paper.AccountUpdate(cash=3))
    paper.admin_update('qqbot', 'bot:demo', paper.AccountUpdate(cash=0))
    with store.connection() as conn:
        account = paper._get(conn, 'qqbot', '04')
        account['spot']['BTC/USDT'] = dict(amount=1, entry_price=100, symbol='BTC/USDT', exchange='okx')
        paper._save(conn, account)
        conn.commit()
    clock[0] += 86400
    life.maintenance_finances()
    ticker.update(price=99, bid=99, ask=99)
    paper.reconcile()
    return pid


def test_export(pg, ledger, clock, monkeypatch):
    pid = mixed(ledger, clock)
    cfgs, source = dashboard_scene(pg, monkeypatch)
    monkeypatch.setattr(public_service, 'global_config', source)
    monkeypatch.setattr(public_service, 'get_token_stats_payload', lambda: {})
    monkeypatch.setattr(
        public_service,
        'build_dashboard_overview',
        lambda symbol: dict(
            agent_summaries=[
                dict(
                    config_id=c['config_id'],
                    display_name=c['title'],
                    title=c['title'],
                    mode=c['mode'],
                    symbols=c.get('symbols', [c['symbol']]),
                    enabled=True,
                    all_orders=[],
                    runtime={},
                    execution={},
                    schedule={},
                )
                for c in cfgs
            ],
            compare_rows=[],
            overview_metrics=dict(agent_count=4, enabled_count=4, runs_24h=dict(finished=3, failed=0, running=1)),
        ),
    )
    app = FastAPI()
    app.include_router(management.router)
    app.include_router(public.router)
    scenes = {}
    prefix = '/api/mcp/paper/'
    with TestClient(app) as client:

        def capture(scene, path, query=None, body=None, status=200):
            method = 'POST' if body else 'GET'
            headers = {} if scene == 'signed-out' else {'Authorization': 'Bearer ' + create_access_token()}
            args = {k: str(v) for k, v in (query or {}).items()}
            response = client.request(method, path, params=args, headers=headers, json=body)
            assert response.status_code == status, response.text
            result = response.json()
            scenes.setdefault(scene, []).append(
                dict(method=method, path=path, query=args, status=status, body=result)
            )
            return result

        accounts = capture('paper-mixed', prefix + 'accounts')['items']
        assert [a['account_status'] for a in accounts] == [
            'active',
            'restricted',
            'bankrupt',
            'active',
            'bankrupt',
        ]
        assert accounts[1]['reserved_cash'] == 50 and accounts[1]['interest_due'] == 7
        assert accounts[2]['can_reset'] and not accounts[-1]['can_reset']
        assert accounts[3]['net_equity'] is None
        for account in accounts:
            assert set(life.FIELDS) <= account.keys()
        full = capture('paper-mixed', prefix + 'dashboard')
        partial = capture('paper-mixed', prefix + 'dashboard', {'limit': 2})
        keys = ('active_accounts', 'restricted_accounts', 'bankrupt_accounts', 'interest_due_total')
        assert [full['summary'][key] for key in keys] == [2, 1, 2, 14]
        assert [partial['summary'][key] for key in keys] == [1, 1, 0, 7]
        for period in ['current_cycle', '7d', '30d', 'all']:
            stats = capture('paper-mixed', prefix + 'statistics', {'period': period})
            assert [stats['current'][key] for key in keys] == [2, 1, 2, 14]
        url = prefix + 'accounts/qqbot/02/positions/' + pid
        denied = capture(
            'paper-adjust', url, body=dict(operation_id='visual-denied', action='add_margin', amount=1), status=400
        )
        assert denied['error_code'] == 'paper_account_restricted' and denied['detail'] == denied['message']
        for amount, due in [(4, 3), (3, 0)]:
            result = capture(
                'paper-adjust',
                url,
                body=dict(operation_id='visual-reduce-' + str(amount), action='reduce_margin', amount=amount),
            )
            assert result['interest_due'] == result['account']['interest_due'] == due
        for i, amount in enumerate((7, 1000, 0.00000001)):
            life.transfer(ledger[0], '01', '03', amount, 'visual-revive-' + str(i))
            view = capture('paper-adjust', prefix + 'accounts', {'user_id': '03'})['items'][0]
            assert view['account_status'] == ('active' if i == 2 else 'bankrupt')
        with store.connection() as conn:
            conn.execute("UPDATE paper_statistics_accounts SET complete=false WHERE user_id='04'")
            conn.commit()
        pending = capture('paper-processing', prefix + 'statistics')
        assert pending['status'] == 'processing' and all(pending['current'][key] is None for key in keys)
        scenes['paper-processing'].append(deepcopy(scenes['paper-mixed'][2]))
        old = deepcopy(scenes['paper-mixed'][0])
        for account in old['body']['items']:
            for key in life.FIELDS:
                account.pop(key)
        scenes['paper-processing'].append(old)
        dash = '/api/public/dashboard'
        public_view = capture('dashboard-mixed', dash)
        assert [a['position_summary']['status'] for a in public_view['agent_summaries']] == [
            'open',
            'flat',
            'open',
            'unknown',
        ]
        observe(cfgs[0], cfgs[0]['symbol'], [dict(side='LONG', amount=1)], clock[0] + 10000000)
        no_price = capture('dashboard-mixed', dash)['agent_summaries'][0]['position_summary']
        assert no_price['status'] == 'open' and no_price['count'] == 1
        assert no_price['unrealized_pnl'] is None and no_price['positions'][0]['mark_price'] is None
        old = deepcopy(scenes['dashboard-mixed'][0])
        for agent in old['body']['agent_summaries']:
            for key in ('position_summary', 'latest_equity', 'return_pct'):
                agent.pop(key)
        scenes['dashboard-mixed'].append(old)
        capture('signed-out', dash)
        capture('signed-out', prefix + 'accounts', status=401)
    data = json.dumps(dict(version=1, scenes=scenes), ensure_ascii=False, allow_nan=False)
    assert 'private-fixture-key' not in data and 'Bearer ' not in data and 'never-public' not in data
    if destination := os.getenv('PAPER_VISUAL_OUTPUT'):
        Path(destination).write_text(data, encoding='utf-8')
