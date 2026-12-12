import json
from types import SimpleNamespace

import pytest

from backend.app.services import dashboard_observations as obs, dashboard_read_model as model, stats_service


def dashboard_scene(pg, monkeypatch):
    symbol = 'BTC/USDT:USDT'
    cfgs = [
        dict(config_id=key, mode=mode, symbol=symbol, title=key)
        for key, mode in [('real', 'REAL'), ('strategy', 'STRATEGY'), ('spot', 'SPOT_DCA'), ('unseen', 'STRATEGY')]
    ]
    cfgs[2].update(symbol='BTC/USDT', symbols=['BTC/USDT', 'ETH/USDT'])
    source = SimpleNamespace(
        get_all_symbol_configs=lambda: cfgs,
        get_config_by_id=lambda cid: next(c for c in cfgs if c['config_id'] == cid),
        get_exchange_credentials=lambda config_id: ('binance', 'private-fixture-key', '', ''),
    )
    monkeypatch.setattr(stats_service, 'global_config', source)
    observed = 1797091200
    obs.observe(
        cfgs[0],
        symbol,
        [
            dict(
                side='LONG',
                amount=0.01,
                entry_price=90000,
                mark_price=92550,
                unrealized_pnl=25.5,
                api_key='never-public',
            )
        ],
        observed,
    )
    obs.observe(cfgs[0], symbol, [], observed - 1)
    obs.observe(cfgs[1], symbol, [], observed)
    with pg() as conn:
        for i in range(2):
            day = f'2026-12-{10 + i}'
            conn.execute(
                "INSERT INTO balance_history(config_id,symbol,timestamp,total_equity) VALUES('real',%s,%s,%s)",
                (symbol, day + ' 12:00:00', 10000 + i * 125.5),
            )
            conn.execute(
                "INSERT INTO mock_balance_history(config_id,symbol,timestamp,total_equity) VALUES('strategy',%s,%s,%s)",
                (symbol, day + ' 12:00:00', 1000 + i * 25),
            )
        for i, pair in enumerate(cfgs[2]['symbols']):
            obs.observe(
                cfgs[2],
                pair,
                [dict(side='SPOT', amount=1, entry_price=200, mark_price=210, unrealized_pnl=10)],
                observed - i,
            )
            conn.execute(
                """INSERT INTO dca_daily_snapshots(config_id,symbol,snapshot_date,total_invested,remaining_cost,market_value)
                         VALUES('spot',%s,'2026-12-11',200,200,210)""",
                (pair,),
            )
        conn.commit()
    return cfgs, source


def test_metrics_match_compare_and_exclude_secrets(pg, monkeypatch):
    cfgs, source = dashboard_scene(pg, monkeypatch)
    cfgs.append(dict(cfgs[0], config_id='same-account'))
    with pg() as conn:
        values = model.load_agent_metrics(conn, cfgs, config_source=source)
    assert 'private-fixture-key' not in json.dumps(values) and 'never-public' not in json.dumps(values)
    assert values['real']['position_summary']['unrealized_pnl'] == 25.5
    assert values['strategy']['position_summary']['status'] == 'flat'
    assert values['spot']['position_summary']['count'] == 2
    assert values['spot']['position_summary']['observed_at'] == 1797091199
    assert values['unseen']['position_summary']['count'] is None
    for series in stats_service.get_equity_compare_payload()['series']:
        for member in series['config_ids']:
            for key in ['latest_equity', 'return_pct']:
                assert values[member][key] == series[key]
    with pg() as conn:
        one = model.load_agent_metrics(conn, [cfgs[2]], 'ETH/USDT', source)
    assert one['spot']['position_summary']['count'] == 1


@pytest.mark.parametrize('count', [1, 25])
def test_constant_query_count(pg, count):
    cfgs = [dict(config_id=str(i), symbol='ETH/USDT', mode='STRATEGY') for i in range(count)]
    with pg() as conn:
        calls = []

        def counted(*args):
            calls.append(args[0])
            return conn.execute(*args)

        wrapper = SimpleNamespace(execute=counted)
        assert model.load_agent_metrics(wrapper, []) == {}
        assert len(model.load_agent_metrics(wrapper, cfgs)) == count
        assert len(calls) == 2
