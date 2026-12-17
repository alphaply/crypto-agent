import time
from types import SimpleNamespace

import ccxt
import pytest

import backend.database as database
from backend.database.schema import initialize_schema
from backend.database.independent import MockIndependentTrading
from backend.utils.independent_exits import IndependentExits, IndependentPositionError
from backend.utils.position_protection import PositionProtection


@pytest.fixture
def local_db(tmp_path, monkeypatch, financial_pg):
    monkeypatch.setattr(database, 'DB_NAME', str(tmp_path / 'independent.db'))
    with database.get_db_conn() as conn:
        pass  # PostgreSQL migrations are installed by financial_pg.
    return MockIndependentTrading('cfg', 'ETH/USDT')


def entry(price=100, amount=1):
    return SimpleNamespace(action='BUY_LIMIT', entry_price=price, amount=amount,
                           stop_loss=None, take_profit=None, reason='test', valid_duration_hours=24)


def fill_entries(store, high=120, low=80):
    return store.monitor(high, low, int((time.time()+120)*1000))


def test_mock_aggregate_mean_cost_partial_exit_and_no_growth(local_db):
    store=local_db
    store.open(entry(100,1), operation_id='one')
    store.open(entry(120,1), operation_id='two')
    fill_entries(store)
    position=store.snapshot()['positions'][0]
    assert position['amount']==2 and position['price']==110
    tp1=store.close('LONG',1,'take_profit_limit',110,price=130)
    store.close('LONG',1,'take_profit_limit',110,price=140)
    store.close('LONG',0,'stop_market',110,trigger_price=90)
    result=store.close('LONG',.5,'market',120, operation_id='reduce')
    assert result['realized_pnl']==5
    assert store.close('LONG',.5,'market',120,operation_id='reduce')==result
    snapshot=store.snapshot()
    assert snapshot['positions'][0]['amount']==1.5
    assert snapshot['positions'][0]['price']==110
    assert sorted(row['remaining'] for row in snapshot['exits'])==[1,1,2]
    assert snapshot['quantity_conflict'] and not snapshot['pending']
    store.open(entry(100,1))
    fill_entries(store,high=115,low=100)
    assert store.snapshot()['positions'][0]['amount']==2.5
    assert store.snapshot()['uncovered']['LONG']==.5
    assert len([row for row in store.snapshot()['exits'] if row['order_id']==tp1['id']])==1
    with database.get_db_conn() as conn:
        assert conn.execute("SELECT balance FROM mock_accounts WHERE config_id='cfg'").fetchone()[0]==10005


def test_mock_conditions_stop_first_and_cycle_cleanup(local_db):
    store=local_db
    store.open(entry())
    fill_entries(store)
    pending=store.open(entry(70,.5))
    store.close('LONG',0,'take_profit_limit',100,price=110)
    store.close('LONG',0,'stop_market',100,trigger_price=90)
    result=fill_entries(store,high=120,low=80)
    assert result['closed']==1
    assert store.snapshot()['positions']==[]
    assert store.snapshot()['entries']==[]
    assert store.snapshot()['exits']==[]
    with database.get_db_conn() as conn:
        assert conn.execute('SELECT status FROM mock_orders WHERE order_id=%s',(pending['id'],)).fetchone()[0]=='CANCELLED'
        assert conn.execute('SELECT balance FROM mock_accounts').fetchone()[0]==9990
        history=conn.execute('SELECT amount,realized_pnl FROM position_history').fetchone()
        assert history['amount']==1 and history['realized_pnl']==-10
    fill_entries(store,high=120,low=80)
    store.open(entry())
    fill_entries(store,high=110,low=95)
    assert store.snapshot()['positions'][0]['amount']==1


def test_mock_exit_created_after_candle_cannot_trigger(local_db):
    store=local_db
    store.open(entry())
    fill_entries(store)
    exit=store.close('LONG',1,'stop_market',100,trigger_price=90)
    store.monitor(110,80,int((time.time()-60)*1000))
    assert store.snapshot()['exits'][0]['id']==exit['id']


def test_mock_stop_precedes_lower_add_and_amendment_cannot_retrofill(local_db):
    store=local_db
    store.open(entry())
    fill_entries(store)
    store.close('LONG',1,'stop_market',100,trigger_price=90)
    add=store.open(entry(70,1))
    result=fill_entries(store,high=100,low=60)
    assert result=={'filled':0,'closed':1}
    assert store.snapshot()['positions']==[]
    with database.get_db_conn() as conn:
        assert conn.execute('SELECT balance FROM mock_accounts').fetchone()[0]==9990
    new=store.open(entry(70,1))
    store.amend_entry(new['id'],entry_price=100)
    store.monitor(110,80,int((time.time()-60)*1000))
    assert store.snapshot()['positions']==[]


def test_real_tiny_exit_amendment_preserves_existing_stop(live_service):
    svc,ex=live_service
    stop=svc.close('ETH/USDT','LONG',1,'stop_market',trigger_price=90)
    with pytest.raises(ValueError,match='remaining amount'):
        svc.amend_exit('ETH/USDT',stop['id'],amount=.00001)
    assert ex.orders[stop['id']]['status']=='open'
    assert svc.snapshot('ETH/USDT')['uncovered']['LONG']==0


def test_mock_available_funds_include_filled_position(local_db):
    local_db.open(entry(100,60))
    fill_entries(local_db)
    assert local_db.snapshot()['available_balance']==4000
    with pytest.raises(ValueError,match='funds'):
        local_db.open(entry(100,50))


def test_mock_exit_caps_ownership_and_amendment(local_db):
    local_db.open(entry())
    fill_entries(local_db)
    first=local_db.close('LONG',.7,'take_profit_limit',100,price=120)
    alternative=local_db.close('LONG',.4,'take_profit_limit',100,price=130)
    assert local_db.snapshot()['quantity_conflict']
    with pytest.raises(ValueError,match='exceed'):
        local_db.close('LONG',1.1,'take_profit_limit',100,price=130)
    local_db.amend_exit(first['id'],amount=.5,current_price=100,price=125)
    local_db.close('LONG',.5,'take_profit_limit',100,price=130)
    with pytest.raises(ValueError,match='owned'):
        MockIndependentTrading('other','ETH/USDT').cancel(first['id'])
    local_db.cancel(first['id'])
    assert len(local_db.snapshot()['exits'])==2
    local_db.cancel(alternative['id'])


class Exchange:
    id='binance'
    apiKey='offline-test'

    def __init__(self):
        self.quantity=0.0
        self.orders={}
        self.calls=[]
        self.timeout_next=False
        self.hide=False
        self.markets={'ETH/USDT:USDT':self.market('ETH/USDT:USDT')}

    def load_markets(self):
        pass

    def market(self,symbol):
        return dict(symbol='ETH/USDT:USDT',contract=True,swap=True,linear=True,contractSize=1)

    def amount_to_precision(self,symbol,amount):
        return str(int((amount+1e-12)*10000)/10000)

    def price_to_precision(self,symbol,price):
        return str(round(price,2))

    def fetch_position_mode(self,symbol):
        return {'hedged':True}

    def fetch_positions(self,symbols):
        return [dict(side='long',contracts=self.quantity,hedged=True)] if self.quantity else []

    def fetch_ticker(self,symbol):
        return {'last':100}

    def create_order(self,symbol,type,side,amount,price,params):
        self.calls.append(dict(type=type,side=side,amount=amount,price=price,params=dict(params)))
        oid=str(len(self.orders)+1)
        row=dict(id=oid,status='open',amount=amount,filled=0,price=price,
                 clientOrderId=params['clientOrderId'],params=dict(params))
        if type=='market' and 'stopLossPrice' not in params:
            row.update(status='closed',filled=amount)
            self.quantity-=amount
        self.orders[oid]=row
        if self.timeout_next:
            self.timeout_next=False
            raise ccxt.RequestTimeout('lost acknowledgement')
        return dict(row)

    def fetch_order(self,oid,symbol,params):
        if self.hide:
            raise ccxt.OrderNotFound('not visible')
        cid=params.get('clientOrderId') or params.get('clientAlgoId')
        for row in self.orders.values():
            if str(row['id'])==str(oid) or (cid and row['clientOrderId']==cid):
                return dict(row)
        raise ccxt.OrderNotFound('not found')

    def cancel_order(self,oid,symbol,params):
        self.orders[str(oid)]['status']='canceled'
        return dict(self.orders[str(oid)])

    def edit_order(self,oid,symbol,type,side,amount,price):
        self.orders[str(oid)].update(amount=amount,price=price)
        return dict(self.orders[str(oid)])


@pytest.fixture
def live_service(local_db):
    ex=Exchange()
    svc=IndependentExits(SimpleNamespace(exchange=ex,config_id='cfg'))
    first=svc.open('ETH/USDT',entry(),operation_id='entry')
    ex.orders[first['id']].update(status='closed',filled=1)
    ex.quantity=1
    svc.reconcile_all()
    return svc,ex


def test_real_fixed_quantities_partial_exit_and_no_whole_position_legs(live_service):
    svc,ex=live_service
    svc.close('ETH/USDT','LONG',.5,'take_profit_limit',price=120)
    svc.close('ETH/USDT','LONG',.5,'take_profit_limit',price=130)
    svc.close('ETH/USDT','LONG',0,'stop_market',trigger_price=90)
    assert ex.calls[-1]['amount']==1
    assert all('closePosition' not in row['params'] and 'closeFraction' not in row['params'] for row in ex.calls)
    svc.close('ETH/USDT','LONG',.2,'market')
    snapshot=svc.snapshot('ETH/USDT')
    assert sorted(row['remaining'] for row in snapshot['exits'])==[.5,.5,1]
    assert snapshot['quantity_conflict'] and not snapshot['pending']
    assert ex.quantity==pytest.approx(.8)
    plan=svc._load('ETH/USDT:USDT','LONG')
    assert plan['legs']==[] and plan['state']=='ACTIVE'
    assert snapshot['uncovered']['LONG']==pytest.approx(0)


def test_real_timeout_reconcile_does_not_replay_and_base_monitor_dispatches(live_service):
    svc,ex=live_service
    ex.timeout_next=True
    with pytest.raises(ccxt.RequestTimeout):
        svc.close('ETH/USDT','LONG',1,'stop_market',trigger_price=90,operation_id='stop')
    count=len(ex.calls)
    ex.hide=True
    assert svc.reconcile_all()[0]['error']
    assert len(ex.calls)==count
    replay=svc.close('ETH/USDT','LONG',1,'stop_market',trigger_price=90,operation_id='stop')
    assert replay['pending']
    ex.hide=False
    PositionProtection(svc.mt).reconcile_all()
    assert len(ex.calls)==count
    assert not svc.snapshot('ETH/USDT')['pending']


def test_real_flat_cleans_old_cycle_before_new_entry(live_service):
    svc,ex=live_service
    stop=svc.close('ETH/USDT','LONG',1,'stop_market',trigger_price=90)
    add=svc.open('ETH/USDT',entry(80,.5))
    old_episode=stop['episode_id']
    svc.close('ETH/USDT','LONG',1,'market')
    assert ex.orders[stop['id']]['status']=='canceled'
    assert ex.orders[add['id']]['status']=='canceled'
    assert svc._load('ETH/USDT:USDT','LONG')['state']=='DONE'
    new=svc.open('ETH/USDT',entry())
    assert new['episode_id']!=old_episode


def test_real_late_entry_fill_with_lagging_empty_position_never_finishes_cycle(live_service):
    svc,ex=live_service
    add=svc.open('ETH/USDT',entry(80,.5))
    original_cancel=ex.cancel_order
    original_positions=ex.fetch_positions
    lag={'remaining':0}
    def cancel(oid,symbol,params):
        result=original_cancel(oid,symbol,params)
        if str(oid)==add['id']:
            ex.orders[str(oid)]['filled']=.5
            ex.quantity+=.5
            result['filled']=.5
            lag['remaining']=1
        return result
    def positions(symbols):
        if lag['remaining']:
            lag['remaining']-=1
            return []
        return original_positions(symbols)
    ex.cancel_order=cancel
    ex.fetch_positions=positions
    svc.close('ETH/USDT','LONG',1,'market')
    assert ex.quantity==.5
    assert svc._load('ETH/USDT:USDT','LONG')['state']=='EXITING'
    # A fresh instance has no in-memory knowledge of the late fill.
    IndependentExits(svc.mt).reconcile_all()
    assert svc._load('ETH/USDT:USDT','LONG')['state']=='ACTIVE'
    assert ex.quantity==.5


def test_real_caps_and_explicit_amend_replacement(live_service):
    svc,ex=live_service
    first=svc.close('ETH/USDT','LONG',.7,'take_profit_limit',price=120)
    svc.close('ETH/USDT','LONG',.4,'take_profit_limit',price=130)
    assert svc.snapshot('ETH/USDT')['quantity_conflict']
    with pytest.raises(ValueError,match='exceed'):
        svc.close('ETH/USDT','LONG',1.1,'take_profit_limit',price=130)
    changed=svc.amend_exit('ETH/USDT',first['id'],amount=.5,price=125,operation_id='amend')
    assert changed['id']!=first['id']
    count=len(ex.calls)
    assert svc.amend_exit('ETH/USDT',first['id'],amount=.5,price=125,operation_id='amend')['id']==changed['id']
    assert len(ex.calls)==count


def test_real_cancel_cannot_silently_restore_pending_replacement(live_service):
    svc,ex=live_service
    stop=svc.close('ETH/USDT','LONG',1,'stop_market',trigger_price=90)
    plan,record=svc._find_order('ETH/USDT',stop['id'])
    record['replacement']=dict(remaining=1,original_filled=0,price=None,trigger_price=92,
                               reason='interrupted amendment',operation_id='amend',client_id=svc._client_id('amend'))
    svc._save(plan)
    count=len(ex.calls)
    with pytest.raises(ValueError,match='replacement'):
        svc.cancel('ETH/USDT',stop['id'])
    assert len(ex.calls)==count and ex.orders[stop['id']]['status']=='open'
    svc.reconcile_all()
    assert len(ex.calls)==count and ex.orders[stop['id']]['status']=='open'
    with pytest.raises(ValueError,match='replacement'):
        svc.cancel('ETH/USDT',stop['id'])


@pytest.mark.parametrize('filled', [.4, 1.0])
def test_real_filled_entry_ack_waits_for_position_across_restart(local_db, filled):
    ex = Exchange()
    svc = IndependentExits(SimpleNamespace(exchange=ex, config_id='cfg'))
    original_create, original_positions = ex.create_order, ex.fetch_positions

    def filled_ack(*args, **kwargs):
        order = original_create(*args, **kwargs)
        ex.orders[order['id']].update(status='closed' if filled == 1 else 'open', filled=filled)
        ex.quantity = filled
        return dict(ex.orders[order['id']])

    ex.create_order = filled_ack
    ex.fetch_positions = lambda symbols: []
    opened = svc.open('ETH/USDT', entry(), operation_id='filled-ack')
    assert opened['protection_state'] != 'DONE'
    from backend.utils.trade_operations import tool_result_status
    assert opened['pending'] and tool_result_status(opened) == 'unknown'
    assert svc._load('ETH/USDT:USDT', 'LONG')['cleanup_fill_unseen'] == filled
    assert len(ex.calls) == 1

    restarted = IndependentExits(svc.mt)
    restarted.reconcile_all()
    with pytest.raises(IndependentPositionError) as blocked:
        restarted.close('ETH/USDT', 'LONG', 0, 'market', operation_id='not-yet-visible')
    assert blocked.value.code == 'trade_recovery_required'
    assert blocked.value.details['reason_code'] == 'cycle_cleanup_unverified'
    assert restarted._load('ETH/USDT:USDT', 'LONG')['state'] != 'DONE'
    assert len(ex.calls) == 1
    assert ex.orders[opened['id']]['status'] == ('closed' if filled == 1 else 'open')

    ex.fetch_positions = original_positions
    restarted.reconcile_all()
    plan = restarted._load('ETH/USDT:USDT', 'LONG')
    assert plan['state'] == 'ACTIVE' and plan['error'] is None
    assert not plan.get('cleanup_fill_unseen') and not plan.get('unobserved_entry_fills')
    replay = restarted.open('ETH/USDT', entry(), operation_id='filled-ack')
    assert replay['id'] == opened['id'] and not replay['pending']
    assert len(ex.calls) == 1


def test_terminal_ack_without_fill_is_queried_before_cycle_cleanup(local_db):
    ex = Exchange()
    svc = IndependentExits(SimpleNamespace(exchange=ex, config_id='cfg'))
    original_create, original_positions = ex.create_order, ex.fetch_positions

    def incomplete_ack(*args, **kwargs):
        order = original_create(*args, **kwargs)
        ex.orders[order['id']].update(status='closed', filled=None)
        ex.quantity = 1
        return dict(ex.orders[order['id']])

    ex.create_order = incomplete_ack
    ex.fetch_positions = lambda symbols: []
    result = svc.open('ETH/USDT', entry(), operation_id='incomplete-ack')
    assert result['pending']  # Incomplete own fill stays pending; maintenance no longer throws.
    plan = svc._load('ETH/USDT:USDT', 'LONG')
    assert plan['state'] != 'DONE'
    assert plan['entries'][0]['id'] == '1' and plan['entries'][0]['fill_pending']
    assert svc.open('ETH/USDT', entry(), operation_id='incomplete-ack')['pending']
    restarted = IndependentExits(svc.mt)
    assert restarted.reconcile_all()[0]['error']
    assert len(ex.calls) == 1

    ex.orders['1']['filled'] = 1
    restarted.reconcile_all()
    assert restarted._load('ETH/USDT:USDT', 'LONG')['cleanup_fill_unseen'] == 1
    ex.fetch_positions = original_positions
    ex.create_order = original_create
    restarted.reconcile_all()
    replay = restarted.open('ETH/USDT', entry(), operation_id='incomplete-ack')
    assert replay['id'] == '1' and not replay['pending'] and len(ex.calls) == 1
    closed = restarted.close('ETH/USDT', 'LONG', 0, operation_id='verified-close')
    assert closed['protection_state'] == 'DONE' and ex.quantity == 0


@pytest.mark.parametrize('unverified_fill', [None, .1, float('nan'), True])
def test_query_keeps_last_verified_fill_until_consistent_response(local_db, unverified_fill):
    ex = Exchange()
    svc = IndependentExits(SimpleNamespace(exchange=ex, config_id='cfg'))
    opened = svc.open('ETH/USDT', entry(), operation_id='partial-entry')
    ex.orders[opened['id']]['filled'] = .4
    ex.quantity = .4
    svc.reconcile_all()
    ex.orders[opened['id']].update(status='closed', filled=unverified_fill)
    assert svc.reconcile_all()[0]['error']
    plan = svc._load('ETH/USDT:USDT', 'LONG')
    assert plan['entries'][0]['filled'] == .4 and plan['entries'][0]['fill_pending']
    assert plan['state'] != 'DONE' and len(ex.calls) == 1
    ex.orders[opened['id']].update(status='canceled', filled=.4)
    IndependentExits(svc.mt).reconcile_all()
    plan = svc._load('ETH/USDT:USDT', 'LONG')
    assert plan['error'] is None and not plan['entries'][0].get('fill_pending')


@pytest.mark.parametrize('position_failure', ['empty', 'timeout'])
def test_unattempted_replacement_never_submits_after_position_failure_or_restart(live_service, position_failure):
    svc, ex = live_service
    stop = svc.close('ETH/USDT', 'LONG', 1, 'stop_market', trigger_price=90)
    original_cancel, original_positions = ex.cancel_order, ex.fetch_positions

    def failed_positions(symbols):
        if position_failure == 'timeout':
            raise ccxt.RequestTimeout('position read timed out after cancellation')
        return []

    def cancel_then_lose_position(*args, **kwargs):
        response = original_cancel(*args, **kwargs)
        ex.fetch_positions = failed_positions
        return response

    ex.cancel_order = cancel_then_lose_position
    with pytest.raises((RuntimeError, ccxt.RequestTimeout)):
        svc.amend_exit('ETH/USDT', stop['id'], trigger_price=95, operation_id='amend-stop')
    plan = svc._load('ETH/USDT:USDT', 'LONG')
    old_stop = plan['exits'][0]
    assert old_stop['status'] == 'canceled' and old_stop['replacement']['operation_id'] == 'amend-stop'
    assert plan['error'] and len(ex.calls) == 2
    if position_failure == 'empty':
        assert svc.snapshot('ETH/USDT')['pending']

    ex.fetch_positions, ex.cancel_order = original_positions, original_cancel
    restarted = IndependentExits(svc.mt)
    restarted.reconcile_all()
    snapshot = restarted.snapshot('ETH/USDT')
    assert not snapshot['pending'] and snapshot['uncovered']['LONG'] == 1
    assert snapshot['exits'] == [] and len(ex.calls) == 2
    recovered = restarted._load('ETH/USDT:USDT','LONG')['exits'][0]
    assert recovered['unattempted_replacement']['operation_id'] == 'amend-stop'
    assert recovered['unattempted_replacement']['status'] == 'not_executed'
    replay = restarted.amend_exit('ETH/USDT', stop['id'], trigger_price=95, operation_id='amend-stop')
    assert replay['id'] == stop['id']
    assert replay['status'] == 'failed'
    restarted.reconcile_all()
    assert len(ex.calls) == 2


def test_unobserved_entry_fill_stops_tool_batch_before_second_order(local_db, monkeypatch):
    import json
    from backend.agent import agent_tools
    from backend.config import config

    ex = Exchange()
    original_create = ex.create_order

    def filled_ack(*args, **kwargs):
        order = original_create(*args, **kwargs)
        ex.orders[order['id']].update(status='closed', filled=1)
        ex.quantity = 1
        return dict(ex.orders[order['id']])

    ex.create_order = filled_ack
    ex.fetch_positions = lambda symbols: []
    monkeypatch.setattr(agent_tools, 'MarketTool', lambda **_: SimpleNamespace(exchange=ex, config_id='cfg'))
    monkeypatch.setattr(config, 'get_config_by_id', lambda _: {
        'config_id': 'cfg', 'mode': 'REAL', 'exit_mode': 'independent_exits',
    })
    order = {'action': 'BUY_LIMIT', 'entry_price': 100, 'amount': 1, 'reason': 'test'}
    result = json.loads(agent_tools.open_position_real.func(orders=[order, order, order], config_id='cfg', symbol='ETH/USDT'))
    assert result['status'] == 'failed'
    assert result['results'][0]['status'] == 'completed'
    assert result['results'][0]['cleanup']['status'] == 'pending'
    assert 'open' in result['results'][0]['continuation']['blocked_actions']
    assert result['results'][1]['status'] == 'failed'
    assert result['results'][1]['execution']['submission_state'] == 'not_submitted'
    assert result['results'][2] == {'status': 'not_executed', 'index': 2, 'blocked_by_index': 1}
    assert len(ex.calls) == 1


@pytest.mark.parametrize('empty_reads', [1, 2])
def test_real_transient_empty_position_never_cancels_active_stop(live_service, empty_reads):
    svc, ex = live_service
    stop = svc.close('ETH/USDT', 'LONG', 1, 'stop_market', trigger_price=90)
    original_positions = ex.fetch_positions
    remaining = empty_reads

    def positions(symbols):
        nonlocal remaining
        if remaining:
            remaining -= 1
            return []
        return original_positions(symbols)

    ex.fetch_positions = positions
    count = len(ex.calls)
    svc.reconcile_all()
    assert svc._load('ETH/USDT:USDT', 'LONG')['state'] == 'ACTIVE'
    assert ex.orders[stop['id']]['status'] == 'open'
    assert len(ex.calls) == count
    IndependentExits(svc.mt).reconcile_all()
    plan = svc._load('ETH/USDT:USDT', 'LONG')
    assert plan['state'] == 'ACTIVE' and plan['error'] is None
    assert 'flat_candidate' not in plan
    assert ex.orders[stop['id']]['status'] == 'open'
    assert len(ex.calls) == count


def test_real_external_flat_requires_later_confirmation_across_restart(live_service, monkeypatch):
    from backend.utils import independent_exits
    svc, ex = live_service
    stop = svc.close('ETH/USDT', 'LONG', 1, 'stop_market', trigger_price=90)
    clock = {'now': 100.0}
    monkeypatch.setattr(independent_exits, 'time', SimpleNamespace(time=lambda: clock['now']))
    ex.quantity = 0
    svc.reconcile_all()
    plan = svc._load('ETH/USDT:USDT', 'LONG')
    assert plan['state'] == 'ACTIVE'
    assert plan['flat_candidate'] == {'first_observed_at': 100.0, 'observations': 1}
    assert ex.orders[stop['id']]['status'] == 'open'

    restarted = IndependentExits(svc.mt)
    clock['now'] += 1
    restarted.reconcile_all()
    assert ex.orders[stop['id']]['status'] == 'open'
    clock['now'] += 1
    restarted.reconcile_all()
    assert restarted._load('ETH/USDT:USDT', 'LONG')['state'] == 'DONE'
    assert ex.orders[stop['id']]['status'] == 'canceled'


def test_real_failed_position_read_breaks_flat_confirmation(live_service, monkeypatch):
    from backend.utils import independent_exits
    svc, ex = live_service
    stop = svc.close('ETH/USDT', 'LONG', 1, 'stop_market', trigger_price=90)
    clock = {'now': 100.0}
    monkeypatch.setattr(independent_exits, 'time', SimpleNamespace(time=lambda: clock['now']))
    ex.quantity = 0
    svc.reconcile_all()
    original_positions = ex.fetch_positions

    def failed_read(symbols):
        raise ccxt.RequestTimeout('position read timed out')

    ex.fetch_positions = failed_read
    clock['now'] += 3
    assert svc.reconcile_all()[0]['error']
    assert 'flat_candidate' not in svc._load('ETH/USDT:USDT', 'LONG')
    assert ex.orders[stop['id']]['status'] == 'open'
    ex.fetch_positions = original_positions
    clock['now'] += 3
    svc.reconcile_all()
    assert svc._load('ETH/USDT:USDT', 'LONG')['state'] == 'ACTIVE'
    assert ex.orders[stop['id']]['status'] == 'open'


@pytest.mark.parametrize('cycle_state', ['MISSING', 'DONE'])
def test_real_close_verified_flat_without_active_cycle_is_skipped(local_db, cycle_state):
    ex = Exchange()
    svc = IndependentExits(SimpleNamespace(exchange=ex, config_id='cfg'))
    if cycle_state == 'DONE':
        plan = svc._new('ETH/USDT:USDT', 'LONG')
        plan['state'] = 'DONE'
        svc._save(plan)
    result = svc.close('ETH/USDT', 'LONG', 0, operation_id='already-flat')
    assert result == {'status': 'skipped', 'reason': 'no_position', 'symbol': 'ETH/USDT:USDT',
                      'pos_side': 'LONG', 'cycle_state': cycle_state, 'position_amount': 0.0}
    assert ex.calls == []


@pytest.mark.parametrize('cycle_state', ['MISSING', 'DONE'])
def test_real_close_untracked_position_auto_syncs_and_competing_owner_still_rejects(local_db, cycle_state):
    ex = Exchange()
    ex.quantity = 3
    original_market = ex.market
    ex.market = lambda symbol: {**original_market(symbol), 'contractSize': .1}
    svc = IndependentExits(SimpleNamespace(exchange=ex, config_id='cfg'))
    if cycle_state == 'DONE':
        plan = svc._new('ETH/USDT:USDT', 'LONG')
        plan['state'] = 'DONE'
        svc._save(plan)
        ex.apiKey = 'different-offline-account'
        svc = IndependentExits(svc.mt)
    result = svc.close('ETH/USDT', 'LONG', 0, 'stop_market', trigger_price=90, operation_id='untracked-sl')
    assert result['status'] in {'open', 'waiting_trigger', 'submitted', 'completed'}
    assert len(ex.calls) == 1
    synced = svc._load('ETH/USDT:USDT', 'LONG')
    assert synced['state'] == 'ACTIVE' and synced['adoption']['source'] == 'auto_sync'

    # Competing active ownership by another configuration must still be rejected.
    other = IndependentExits(SimpleNamespace(exchange=ex, config_id='other-cfg'))
    with pytest.raises(IndependentPositionError) as caught:
        other.close('ETH/USDT', 'LONG', 0, operation_id='competing-close')
    assert caught.value.code == 'independent_position_cycle_missing'
    assert caught.value.details['reason_code'] == 'competing_ownership'


def test_real_short_sl_and_tp_bypass_stale_verification_gates(local_db, monkeypatch):
    import json
    from backend.agent import agent_tools
    from backend.agent.agent_models import CloseOrder
    from backend.agent.unified_trading import execute_v3_actions
    from backend.config import config
    from backend.utils import position_management as management
    from backend.utils import visible_management

    ex = Exchange()
    ex.quantity = 0.004
    original_market = ex.market
    ex.market = lambda symbol: {**original_market(symbol), 'symbol': 'BTC/USDT:USDT', 'base': 'BTC', 'contractSize': 1.0}
    ex.markets['BTC/USDT:USDT'] = ex.market('BTC/USDT:USDT')
    ex.fetch_positions = lambda symbols: [{'symbol': 'BTC/USDT:USDT', 'side': 'short', 'contracts': ex.quantity, 'hedged': True, 'entryPrice': 45500.0}]
    ex.fetch_ticker = lambda symbol: {'last': 45500.0}
    ex.fetch_my_trades = lambda *a, **k: []
    ex.fetch_open_orders = lambda symbol, params=None: [
        dict(o, symbol=symbol, info={'closePosition': True} if o.get('type') == 'stop_market' else {})
        for o in ex.orders.values()
        if o.get('status') == 'open'
        and ((params or {}).get('trigger') is True) == (o.get('type') == 'stop_market')
    ]
    runtime_cfg = {'config_id': 'cfg', 'mode': 'REAL', 'exit_mode': 'independent_exits', 'symbols': ['BTC/USDT']}
    mt = SimpleNamespace(
        exchange=ex,
        config_id='cfg',
        runtime_config=runtime_cfg,
        get_account_status=lambda *a, **k: {'available_balance': 100.0, 'positions': [], 'real_open_orders': []},
    )
    monkeypatch.setattr(config, 'get_config_by_id', lambda _: runtime_cfg)
    monkeypatch.setattr(agent_tools, 'MarketTool', lambda **_: mt)
    monkeypatch.setattr('backend.utils.market_data.MarketTool', lambda **_: mt)
    claim = visible_management.claim_management(mt, 'BTC/USDT:USDT', 'SHORT')
    with database.get_db_conn() as conn:
        conn.execute('INSERT INTO visible_management_actions(claim_id,owner,version,operation_id,state,payload) VALUES(%s,%s,%s,%s,%s,%s)',
                     (claim['claim_id'], 'cfg', claim['version'], 'stale-op', 'unknown', json.dumps({'symbol': 'BTC/USDT:USDT'})))
        conn.execute('INSERT INTO position_management_actions(account_scope,symbol,side,owner,operation_id,state,updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s)',
                     (visible_management._legacy_scope(mt), 'BTC/USDT:USDT', 'SHORT', 'cfg', 'stale-legacy-op', 'unresolved', 0))
        conn.commit()

    v3_res = execute_v3_actions(
        {
            'contract_version': 3,
            'actions': [
                {'action': 'close', 'symbol': 'BTC/USDT', 'side': 'SHORT', 'order_type': 'stop_market',
                 'trigger_price': 46500, 'close_all': True, 'reason': '补挂全仓止损'},
                {'action': 'close', 'symbol': 'BTC/USDT', 'side': 'SHORT', 'order_type': 'limit',
                 'price': 44650, 'amount': 0.002, 'reason': 'TP1 分批止盈 50%'},
            ],
        },
        config_id='cfg',
        symbol='BTC/USDT',
        config=runtime_cfg,
        operation_id='v3-short-sl-tp',
    )
    assert 'requires verification' not in json.dumps(v3_res)
    assert [row['status'] for row in v3_res['results']] == ['submitted', 'submitted'], v3_res

    create = ex.create_order
    def record_order(symbol, type, side, amount, price, params):
        res = create(symbol, type, side, amount, price, params)
        ex.orders[str(res['id'])].update(type=type, side=side, info=dict(params))
        return res
    ex.create_order = record_order
    mkt_res = json.loads(agent_tools.close_position_real.func(
        orders=[CloseOrder(pos_side='SHORT', exit_type='market', amount=0.001, reason='即时市价减仓')],
        config_id='cfg',
        symbol='BTC/USDT',
    ))
    assert mkt_res['status'] in {'submitted', 'completed'}, mkt_res['results'][0].get('error') or mkt_res
    assert 'requires verification' not in json.dumps(mkt_res)
    assert len(ex.calls) == 3

    from backend.agent.unified_dispatch import refresh_native_operation
    cond_calls = []
    orig_fetch_order = ex.fetch_order
    def conditional_only(oid, symbol, params=None):
        cond_calls.append(dict(params or {}))
        if not (params or {}).get('trigger'):
            raise ccxt.OrderNotFound('trigger orders require trigger=True')
        return orig_fetch_order(oid, symbol, params)
    ex.fetch_order = conditional_only
    sl_native = v3_res['results'][0]['result']['order_id']
    refreshed = refresh_native_operation(
        'cfg', 'BTC/USDT', 'v3-short-sl-tp:0',
        v3_res['results'][0]['result'],
        market_tool=mt,
    )
    assert refreshed is not None and refreshed.get('status') in {'submitted', 'completed'}
    assert str(refreshed.get('order_id', '')).endswith(sl_native.split(':', 1)[-1])
    assert any(call.get('trigger') is True for call in cond_calls)


def test_real_close_pending_entry_does_not_skip_or_submit_exit(local_db):
    ex = Exchange()
    svc = IndependentExits(SimpleNamespace(exchange=ex, config_id='cfg'))
    opened = svc.open('ETH/USDT', entry(), operation_id='waiting-entry')
    with pytest.raises(ValueError, match='already filled'):
        svc.close('ETH/USDT', 'LONG', 0, operation_id='before-fill')
    assert svc._load('ETH/USDT:USDT', 'LONG')['state'] == 'WAITING'
    assert ex.orders[opened['id']]['status'] == 'open' and len(ex.calls) == 1


@pytest.mark.parametrize('response', [None, [{'side': 'long'}], [{'side': 'long', 'contracts': float('nan')}],
                                      [{'side': 'unknown', 'contracts': 1}]])
def test_real_close_invalid_position_read_is_not_flat(local_db, response):
    ex = Exchange()
    ex.fetch_positions = lambda symbols: response
    svc = IndependentExits(SimpleNamespace(exchange=ex, config_id='cfg'))
    with pytest.raises((ValueError, RuntimeError)):
        svc.close('ETH/USDT', 'LONG', 0, operation_id='unverified')
    assert ex.calls == []


def test_real_close_failed_position_read_is_not_flat(local_db):
    ex = Exchange()

    def failed_read(symbols):
        raise ccxt.RequestTimeout('position read timed out')

    ex.fetch_positions = failed_read
    svc = IndependentExits(SimpleNamespace(exchange=ex, config_id='cfg'))
    with pytest.raises(ccxt.RequestTimeout):
        svc.close('ETH/USDT', 'LONG', 0, operation_id='unverified')
    assert ex.calls == []


def test_attached_partial_reduce_is_proportional_and_expired_position_stays_visible(local_db):
    for oid,price in [('one',100),('two',120)]:
        database.create_mock_order('ETH/USDT','BUY',price,1,80,140,'cfg',config_id='cfg',order_id=oid,
                                   expire_at=time.time()-60)
        database.update_mock_order_filled(oid)
    assert len(database.get_mock_orders('ETH/USDT',config_id='cfg'))==2
    result=database._mock_trading_store.reduce_positions('cfg','ETH/USDT','LONG',.5,120)
    assert result['realized_pnl']==5
    rows=database.get_mock_orders('ETH/USDT',config_id='cfg')
    assert [row['amount'] for row in rows]==[.75,.75]
    database.close_mock_order('one',120,15)
    before=database.get_mock_account('cfg','ETH/USDT')['balance']
    database.close_mock_order('one',120,15)
    assert database.get_mock_account('cfg','ETH/USDT')['balance']==before


@pytest.mark.parametrize('previous_fill, ack_fill', [(0.0, None), (0.2, 0.1)],
                         ids=['cancel-ack-missing-fill', 'cancel-ack-regressed-fill'])
def test_real_cleanup_unverified_cancel_fill_retains_cycle_until_position_visible(
        live_service, monkeypatch, previous_fill, ack_fill):
    svc, ex = live_service
    add = svc.open('ETH/USDT', entry(80, .5), operation_id='late-fill-entry')
    if previous_fill:
        ex.orders[add['id']]['filled'] = previous_fill
        ex.quantity += previous_fill
        svc.reconcile_all()

    original_cancel, original_positions, original_query = ex.cancel_order, ex.fetch_positions, ex.fetch_order
    lag = {'hidden': False, 'fill_hidden': True}
    canceled_ids, queried_ids = [], []

    def cancel(order_id, symbol, params):
        canceled_ids.append(str(order_id))
        result = original_cancel(order_id, symbol, params)
        if str(order_id) == add['id']:
            # The pending entry fills during cancellation, but the terminal ACK
            # omits its cumulative fill or reports less than already verified.
            ex.orders[str(order_id)]['filled'] = .5
            ex.quantity += .5 - previous_fill
            result['filled'] = ack_fill
            lag['hidden'] = True
        return result

    def positions(symbols):
        return [] if lag['hidden'] else original_positions(symbols)

    def query(order_id, symbol, params):
        queried_ids.append(str(order_id))
        result = original_query(order_id, symbol, params)
        if lag['hidden'] and lag['fill_hidden'] and str(order_id) == add['id']:
            result['filled'] = ack_fill
        return result

    monkeypatch.setattr(ex, 'cancel_order', cancel)
    monkeypatch.setattr(ex, 'fetch_positions', positions)
    monkeypatch.setattr(ex, 'fetch_order', query)
    result = svc.close('ETH/USDT', 'LONG', 0, 'market', operation_id='full-close')
    assert result['pending']  # Legacy projection retains cleanup pending without throwing.

    plan = svc._load('ETH/USDT:USDT', 'LONG')
    canceled_entry = next(record for record in plan['entries'] if record['id'] == add['id'])
    assert plan['state'] != 'DONE' and plan['error']
    assert canceled_entry['fill_pending'] is True
    assert any(item['client_id'] == canceled_entry['client_id']
               for item in svc.snapshot('ETH/USDT')['unresolved_orders'])
    assert canceled_entry['filled'] == pytest.approx(previous_fill)
    assert canceled_ids == [add['id']]
    assert ex.quantity == pytest.approx(.5 - previous_fill)
    submitted = len(ex.calls)
    lag['fill_hidden'] = False

    restarted = IndependentExits(svc.mt)
    replay = restarted.close('ETH/USDT', 'LONG', 0, 'market', operation_id='full-close')
    assert replay['pending'] is True
    assert len(ex.calls) == submitted and canceled_ids == [add['id']]
    queried_ids.clear()
    restarted.reconcile_all()
    assert add['id'] in queried_ids
    plan = restarted._load('ETH/USDT:USDT', 'LONG')
    canceled_entry = next(record for record in plan['entries'] if record['id'] == add['id'])
    assert canceled_entry['filled'] == pytest.approx(.5)
    assert not canceled_entry.get('fill_pending')
    assert plan['cleanup_fill_unseen'] == pytest.approx(.5 - previous_fill)
    assert plan['state'] != 'DONE' and plan['error']
    restarted.reconcile_all()
    assert restarted.snapshot('ETH/USDT')['pending'] is True
    assert restarted._load('ETH/USDT:USDT', 'LONG')['state'] != 'DONE'
    assert len(ex.calls) == submitted and canceled_ids == [add['id']]

    lag['hidden'] = False
    restarted.reconcile_all()
    assert restarted._load('ETH/USDT:USDT', 'LONG')['state'] == 'ACTIVE'
    restarted.reconcile_all()
    plan = restarted._load('ETH/USDT:USDT', 'LONG')
    assert plan['state'] == 'ACTIVE' and plan['error'] is None
    assert not plan.get('cleanup_fill_unseen') and not plan.get('unobserved_entry_fills')
    assert ex.quantity == pytest.approx(.5 - previous_fill)
    assert len(ex.calls) == submitted and canceled_ids == [add['id']]


def test_cancel_ack_without_fill_keeps_terminal_status_through_stale_open_read(live_service):
    svc, ex = live_service
    stop = svc.close('ETH/USDT', 'LONG', 1, 'stop_market', trigger_price=90)
    original_cancel, original_query = ex.cancel_order, ex.fetch_order
    cancellations = []

    def cancel(*args, **kwargs):
        cancellations.append(args[0])
        response = original_cancel(*args, **kwargs)
        response['filled'] = None
        return response

    def stale_query(*args, **kwargs):
        response = original_query(*args, **kwargs)
        if cancellations and str(response['id']) == stop['id']:
            response.update(status='open', filled=0)
        return response

    ex.cancel_order = cancel
    ex.fetch_order = stale_query
    svc.amend_exit('ETH/USDT', stop['id'], trigger_price=95, operation_id='amend-stop')
    restarted = IndependentExits(svc.mt)
    assert restarted.reconcile_all()[0]['error']
    plan = restarted._load('ETH/USDT:USDT', 'LONG')
    assert plan['exits'][0]['status'] == 'canceled' and plan['exits'][0]['fill_pending']
    assert len(ex.calls) == 3 and cancellations == [stop['id']]
    ex.fetch_order = original_query
    restarted.reconcile_all()
    snapshot = restarted.snapshot('ETH/USDT')
    assert not snapshot['pending'] and snapshot['uncovered']['LONG'] == 0
    assert len(snapshot['exits']) == 1 and snapshot['exits'][0]['trigger_price'] == 95
    assert len(ex.calls) == 3 and cancellations == [stop['id']]


def _ack_only():
    from backend.utils.trade_operations import financial_ack_only
    return financial_ack_only.set(True)


def _reset_ack_only(token):
    from backend.utils.trade_operations import financial_ack_only
    financial_ack_only.reset(token)


@pytest.mark.parametrize('ack_only', [True, False])
@pytest.mark.parametrize('readback', ['stale', 'unavailable'])
@pytest.mark.parametrize('ack_style', ['missing_fill', 'binance'])
def test_edit_replaces_confirmed_cancel_without_waiting_for_fill(live_service, ack_only, readback, ack_style):
    """A delayed read after the ACK cannot turn a resize into cancel-only."""
    svc, ex = live_service
    take_profit = svc.close('ETH/USDT', 'LONG', .5, 'stop_market', trigger_price=90, contract_version=2)
    original_cancel, original_query = ex.cancel_order, ex.fetch_order
    reads, cancellations = [], []

    def cancel_without_fill(oid, symbol, params):
        response = original_cancel(oid, symbol, params)
        cancellations.append(str(oid))
        if ack_style == 'binance':
            return {'id': str(oid), 'status': None, 'filled': 0,
                    'info': {'algoId': str(oid), 'code': '200'}}
        response['filled'] = None  # A cancellation ACK need not quantify the target.
        return response

    def counted_query(oid, symbol, params):
        reads.append(str(oid))
        if str(oid) in cancellations:
            if readback == 'unavailable':
                raise ccxt.RequestTimeout('order read unavailable')
            return {**original_query(oid, symbol, params), 'status': 'open', 'filled': None}
        return original_query(oid, symbol, params)

    ex.cancel_order, ex.fetch_order = cancel_without_fill, counted_query
    submitted = len(ex.calls)
    token = _ack_only() if ack_only else None
    try:
        result = svc.edit('ETH/USDT', take_profit['id'], remaining_amount=.3,
                          reason='resize', operation_id='ack-only-resize')
    finally:
        if token is not None:
            _reset_ack_only(token)
    assert result['edit_method'] == 'cancel_replace'
    assert not result.get('replacement_error'), result
    assert result['status'] in {'submitted', 'completed'}, result
    assert len(ex.calls) == submitted + 1
    plan = svc._load('ETH/USDT:USDT', 'LONG')
    old = next(record for record in plan['exits'] if record['id'] == take_profit['id'])
    assert old['status'] == 'canceled'
    assert old['fill_pending'] and not old.get('unattempted_replacement')
    assert not old.get('replacement_error')
    successors = [record for record in plan['exits'] if str(record.get('replaces')) == str(take_profit['id'])]
    assert len(successors) == 1 and successors[0]['amount'] == pytest.approx(.3)
    assert cancellations == [str(take_profit['id'])]
    token = _ack_only() if ack_only else None
    try:
        svc.edit('ETH/USDT', take_profit['id'], remaining_amount=.3,
                 reason='resize', operation_id='ack-only-resize')
    finally:
        if token is not None:
            _reset_ack_only(token)
    assert len(ex.calls) == submitted + 1


def test_ack_only_dynamic_stop_successor_ignores_unverifiable_cancel_fill(live_service):
    """A dynamic successor covers whatever the position holds, so it never waits on the old fill."""
    svc, ex = live_service
    stop = svc.close('ETH/USDT', 'LONG', .5, 'stop_market', trigger_price=90)
    plan = svc._load('ETH/USDT:USDT', 'LONG')
    plan['exits'][0].update(quantity_mode='all', amount=None)  # dynamic all: covers whatever the position holds
    svc._save(plan)
    original_cancel, original_query = ex.cancel_order, ex.fetch_order
    cancelled = []

    def cancel_without_fill(oid, symbol, params):
        cancelled.append(str(oid))
        response = original_cancel(oid, symbol, params)
        response['filled'] = None
        return response

    def unavailable_after_cancel(oid, symbol, params):
        if cancelled and str(oid) == str(stop['id']):
            raise ccxt.RequestTimeout('fill read unavailable')
        return original_query(oid, symbol, params)

    ex.cancel_order, ex.fetch_order = cancel_without_fill, unavailable_after_cancel
    submitted = len(ex.calls)
    token = _ack_only()
    try:
        result = svc.edit('ETH/USDT', stop['id'], trigger_price=95,
                          reason='widen stop', operation_id='ack-only-widen')
    finally:
        _reset_ack_only(token)
    assert not result.get('replacement_error'), result
    assert result['trigger_price'] == pytest.approx(95)
    assert len(ex.calls) == submitted + 1
    plan = svc._load('ETH/USDT:USDT', 'LONG')
    old = next(record for record in plan['exits'] if record['id'] == stop['id'])
    assert old['quantity_mode'] == 'all' and old['status'] == 'canceled'
    assert not old.get('unattempted_replacement')
    successors = [record for record in plan['exits'] if str(record.get('replaces')) == str(stop['id'])]
    assert len(successors) == 1 and successors[0]['trigger_price'] == pytest.approx(95)


def test_unmanaged_order_cancellation_in_independent_exits(live_service):
    svc, ex = live_service
    # When an order is not tracked in the independent plan, but is on exchange
    ex.fetch_open_orders = lambda sym, params=None: [{'id': 'ext-manual-999', 'symbol': 'ETH/USDT:USDT', 'side': 'sell', 'type': 'limit'}]
    ex.cancel_order = lambda oid, sym, params=None: {'id': oid, 'status': 'canceled'}

    result = svc.cancel('ETH/USDT', 'ext-manual-999')
    assert result['status'] == 'completed'
    assert result.get('unmanaged') is True
    assert result['order_id'] == 'ext-manual-999'



@pytest.fixture(autouse=True)
def _postgres_storage(financial_pg):
    """Run original financial contracts against an isolated PostgreSQL schema."""
    yield
