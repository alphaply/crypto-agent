"""Unit tests for scheduler client caching and idle polling throttles."""
from types import SimpleNamespace

from backend.app.core import scheduler


def test_sync_execution_reuses_and_retires_market_tool(monkeypatch):
    created = []
    closed = []

    class FakeMarketTool:
        def __init__(self, config_id=None):
            self.config_id = config_id
            self.exchange = SimpleNamespace(id='binanceusdm')
            created.append(self)

        def close(self):
            closed.append(self)

    class FakeLedger:
        def __init__(self, ex, cid, symbol):
            self.scope = 'scope'
            self.symbol = symbol
            self.index_state = {'complete': False}

        def sync(self, require_index=False):
            return {}

        def index_saved_plans(self):
            return self.index_state

        def reconcile_conditional_children(self):
            return 0

    monkeypatch.setattr(scheduler, 'MarketTool', FakeMarketTool)
    monkeypatch.setattr(scheduler, '_execution_sync_clients', {})
    monkeypatch.setattr(scheduler, '_execution_sync_futures', {})
    monkeypatch.setattr(scheduler, '_protection_clients', {})
    monkeypatch.setattr('backend.utils.execution_ledger.ExecutionLedger', FakeLedger)
    monkeypatch.setattr('backend.utils.execution_stream.ensure_stream', lambda *a, **kw: None)
    monkeypatch.setattr('backend.utils.execution_metrics.update_post_exit', lambda *a, **kw: None)
    monkeypatch.setattr('backend.utils.real_returns.sync_binance_cashflows', lambda *a, **kw: {})
    monkeypatch.setattr('backend.mcp.exchange_runtime.retire_runtime_caches', lambda: None)

    cfg = {'config_id': 'cfg-cache', 'mode': 'REAL', 'symbol': 'BTC/USDT:USDT'}
    scheduler._sync_execution(cfg)
    scheduler._sync_execution(cfg)
    assert len(created) == 1
    assert len(closed) == 0

    # Config change rebuilds client and closes stale one
    cfg_updated = {'config_id': 'cfg-cache', 'mode': 'REAL', 'symbol': 'ETH/USDT:USDT'}
    scheduler._sync_execution(cfg_updated)
    assert len(created) == 2
    assert closed == [created[0]]

    # Removed config retires cached client
    scheduler._retire_scheduler_clients({})
    assert closed == [created[0], created[1]]
    assert 'cfg-cache' not in scheduler._execution_sync_clients


def test_sync_execution_evicts_client_on_error(monkeypatch):
    created = []
    closed = []

    class FakeMarketTool:
        def __init__(self, config_id=None):
            self.exchange = SimpleNamespace(id='binanceusdm')
            created.append(self)

        def close(self):
            closed.append(self)

    monkeypatch.setattr(scheduler, 'MarketTool', FakeMarketTool)
    monkeypatch.setattr(scheduler, '_execution_sync_clients', {})

    # Missing 'symbol' raises KeyError in the outer _sync_execution try/except block
    cfg = {'config_id': 'cfg-err', 'mode': 'REAL'}
    scheduler._sync_execution(cfg)
    assert len(created) == 1
    assert len(closed) == 1
    assert 'cfg-err' not in scheduler._execution_sync_clients


def test_submit_execution_sync_respects_60s_default_throttle(monkeypatch):
    now = [1000.0]
    submitted = []

    monkeypatch.setattr(scheduler.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(scheduler, '_execution_sync_last', {})
    monkeypatch.setattr(scheduler, '_execution_sync_futures', {})
    monkeypatch.setattr(scheduler, '_execution_sync_executor', object())
    monkeypatch.setattr(
        scheduler,
        'submit_capacity',
        lambda ex, role, fn, arg, critical=True: submitted.append(arg['config_id']) or SimpleNamespace(done=lambda: True),
    )

    cfg = {'config_id': 'cfg-throttle', 'mode': 'REAL', 'symbol': 'BTC/USDT:USDT'}
    scheduler._submit_execution_sync(cfg)
    assert submitted == ['cfg-throttle']

    now[0] = 1045.0  # < 60s -> skipped
    scheduler._submit_execution_sync(cfg)
    assert submitted == ['cfg-throttle']

    now[0] = 1061.0  # >= 60s -> allowed
    scheduler._submit_execution_sync(cfg)
    assert submitted == ['cfg-throttle', 'cfg-throttle']


def test_tick_background_receipts_throttles_idle_polls_only(monkeypatch):
    now = [500.0]
    calls = []

    monkeypatch.setattr(scheduler.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(scheduler, '_background_receipt_future', None)
    monkeypatch.setattr(scheduler, '_background_receipt_cursor', None)
    monkeypatch.setattr(scheduler, '_background_receipt_last_at', 0.0)
    monkeypatch.setattr(scheduler, '_get_maintenance_executor', lambda: object())
    monkeypatch.setattr('backend.utils.trade_operations.reconcile_background_receipts', lambda **kw: {'next_cursor': None})
    monkeypatch.setattr(
        scheduler,
        'submit_capacity',
        lambda ex, role, fn, critical=True, **kw: calls.append(kw) or SimpleNamespace(
            done=lambda: True, result=lambda: {'next_cursor': None}
        ),
    )

    scheduler._tick_background_receipts()
    assert len(calls) == 1

    now[0] = 505.0  # < 15s and no cursor -> throttled
    scheduler._tick_background_receipts()
    assert len(calls) == 1

    now[0] = 516.0  # >= 15s -> runs
    scheduler._tick_background_receipts()
    assert len(calls) == 2

    # Pending cursor bypasses throttle immediately
    scheduler._background_receipt_future = SimpleNamespace(done=lambda: True, result=lambda: {'next_cursor': 42})
    scheduler._tick_background_receipts()
    assert len(calls) == 3
    assert calls[-1]['after_cursor'] == 42


def test_protection_tick_returns_active_flag(monkeypatch):
    class FakeCursor:
        def __init__(self, rows):
            self.rows = rows
        def __iter__(self):
            return iter(self.rows)
        def fetchall(self):
            return self.rows

    class FakeConn:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, sql, *args, **kwargs):
            return FakeCursor([])
        def commit(self):
            pass

    active_rows = [[]]
    monkeypatch.setattr('backend.database.get_db_conn', lambda: FakeConn())
    monkeypatch.setattr('backend.storage.table_names', lambda conn: set())
    monkeypatch.setattr('backend.utils.protection_scan.active_plan_page', lambda conn, **kw: active_rows[0])
    monkeypatch.setattr('backend.utils.protection_scan.recent_completed_page', lambda conn, **kw: [])
    monkeypatch.setattr('backend.mcp.settings.maintenance_profiles', lambda: [])
    monkeypatch.setattr(scheduler.global_config, 'get_all_symbol_configs', lambda: [])
    monkeypatch.setattr(scheduler, '_protection_executor', object())
    monkeypatch.setattr(scheduler, '_protection_futures', {})
    monkeypatch.setattr(scheduler, '_submit_execution_sync', lambda cfg: None)
    monkeypatch.setattr(scheduler, '_retire_scheduler_clients', lambda cfgs: None)
    monkeypatch.setattr(scheduler, '_tick_background_receipts', lambda: None)
    monkeypatch.setattr('backend.utils.execution_stream.stop_unused_streams', lambda: None)
    monkeypatch.setattr(scheduler, 'submit_capacity', lambda *a, **kw: SimpleNamespace(done=lambda: True))

    assert scheduler.protection_tick() is False

    active_rows[0] = [{'rowid': 1, 'config_id': 'cfg-1', 'state': 'ACTIVE', 'updated_at': 0}]
    assert scheduler.protection_tick() is True
