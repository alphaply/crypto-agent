import concurrent.futures
import hashlib
import json
from backend import storage
import time
import threading
import uuid
from contextlib import nullcontext
from datetime import datetime

import pytz
from dotenv import load_dotenv

from backend.agent.agent_graph import run_agent_for_config
from backend.config import config as global_config
from backend.database import init_db
from backend.utils.logger import setup_logger
from backend.utils.llm_utils import sync_langsmith_environment
from backend.utils.market_data import MarketTool
from backend.utils.run_schedule import latest_dca_slot, dca_cycle_id
from backend.utils.runtime_capacity import (CapacityBusy, get_capacity_manager,
                                           positive_setting, submit_capacity, current_capacity)
from backend.storage import agent_queue


load_dotenv()

TZ_CN = pytz.timezone(getattr(global_config, "timezone", "Asia/Shanghai"))
logger = setup_logger("MainScheduler")

_last_run_times = {}
_agent_executor = None
_maintenance_executor = None
_running_agent_futures = {}
_running_maintenance_futures = {}
_scheduler_lock = threading.RLock()
_last_heartbeat_key = None
_protection_thread = None
_protection_futures = {}
_protection_executor = None
_protection_clients = {}
_disabled_mock_maintenance_at = {}
_mcp_spot_maintenance_at = {}
_execution_sync_futures = {}
_execution_sync_executor = None
_execution_sync_last = {}
_execution_sync_clients = {}
_exclusive_maintenance_retry = {}
_maintenance_run_locks = {}
_plan_scan_cursor = 0
_recent_plan_scan_cursor = (0, 0)
_protection_scan_progress = {}
_background_receipt_future = None
_background_receipt_cursor = None
_background_receipt_last_at = 0.0
_dispatch_cursor = 0
_queue_wakeup = threading.Event()
_queue_thread = None
_queue_owner = uuid.uuid4().hex

AGENT_JOB_TYPE = "agent"
MAINTENANCE_JOB_TYPE = "maintenance"


def _scheduler_max_workers() -> int:
    configured = positive_setting('SCHEDULER_MAX_WORKERS', get_capacity_manager().role_limits['agent'])
    return configured


def _maintenance_max_workers() -> int:
    return positive_setting('SCHEDULER_MAINTENANCE_WORKERS', get_capacity_manager().role_limits['maintenance'])


def _get_agent_executor():
    global _agent_executor
    with _scheduler_lock:
        if _agent_executor is None:
            _agent_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=_scheduler_max_workers(),
                thread_name_prefix="agent-job",
            )
        return _agent_executor


def _get_maintenance_executor():
    global _maintenance_executor
    with _scheduler_lock:
        if _maintenance_executor is None:
            _maintenance_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=_maintenance_max_workers(),
                thread_name_prefix="scheduler-maintenance",
            )
        return _maintenance_executor


def _timestamp() -> str:
    return datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S")


def _scheduled_at(now: datetime) -> str:
    return now.replace(second=0, microsecond=0).strftime("%Y-%m-%d %H:%M:00")


def _insert_scheduler_run(config_id: str, job_type: str, scheduled_at: str, status: str = "QUEUED", error: str | None = None) -> bool:
    from backend.database import get_db_conn

    now_str = _timestamp()
    try:
        with get_db_conn() as conn:
            conn.execute(
                """
                INSERT INTO scheduler_runs (
                    config_id, job_type, scheduled_at, status, started_at,
                    finished_at, error, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(config_id),
                    str(job_type),
                    str(scheduled_at),
                    str(status),
                    now_str if status == "RUNNING" else None,
                    now_str if status.startswith("SKIPPED") else None,
                    error,
                    now_str,
                    now_str,
                ),
            )
            conn.commit()
        return True
    except storage.IntegrityError:
        return False


def _mark_scheduler_run(config_id: str, job_type: str, scheduled_at: str, status: str, error: str | None = None, *, scheduler_run_id=None) -> None:
    from backend.database import get_db_conn

    now_str = _timestamp()
    started_at_sql = ", started_at = COALESCE(started_at, %s)" if status == "RUNNING" else ""
    finished_at_sql = ", finished_at = %s" if status in {"FINISHED", "FAILED", "SKIPPED_RUNNING", "SKIPPED_CAPACITY"} else ""
    params = [status]
    if status == "RUNNING":
        params.append(now_str)
    if status in {"FINISHED", "FAILED", "SKIPPED_RUNNING", "SKIPPED_CAPACITY"}:
        params.append(now_str)
    params.extend([error, now_str])
    predicate = 'id=%s' if scheduler_run_id is not None else 'config_id=%s AND job_type=%s AND scheduled_at=%s AND trigger_key=\'\''
    params.extend([scheduler_run_id] if scheduler_run_id is not None else [str(config_id), str(job_type), str(scheduled_at)])

    with get_db_conn() as conn:
        conn.execute(
            f"""
            UPDATE scheduler_runs
            SET status = %s{started_at_sql}{finished_at_sql},
                error = %s,
                updated_at = %s
            WHERE {predicate}
            """,
            tuple(params),
        )
        conn.commit()


def _mark_scheduler_progress(config_id: str, scheduled_at: str, event: dict, *, scheduler_run_id=None) -> None:
    """Persist model/tool progress so the dashboard can follow an active task."""
    from backend.database import get_db_conn

    phase = str(event.get("phase") or "working")
    message = str(event.get("message") or "")
    reasoning = event.get("reasoning_content")
    reasoning_tokens = event.get("reasoning_tokens")
    tool_calls = event.get("tool_calls")
    assignments = ["phase = %s", "progress_message = %s", "updated_at = %s"]
    params = [phase, message, _timestamp()]
    if reasoning is not None:
        assignments.append("reasoning_content = %s")
        params.append(str(reasoning or ""))
    if reasoning_tokens is not None:
        assignments.append("reasoning_tokens = %s")
        params.append(max(int(reasoning_tokens or 0), 0))
    if tool_calls is not None:
        assignments.append("tool_calls_json = %s")
        params.append(json.dumps(tool_calls, ensure_ascii=False, default=str))
    if event.get('reasoning_diagnostics') is not None:
        assignments.append('reasoning_diagnostics = %s')
        params.append(json.dumps(event['reasoning_diagnostics'], ensure_ascii=False))
    if event.get('decision') is not None:
        assignments.append('decision_json = %s')
        params.append(json.dumps(event['decision'], ensure_ascii=False, default=str))
    predicate = 'id=%s' if scheduler_run_id is not None else 'config_id=%s AND job_type=%s AND scheduled_at=%s AND trigger_key=\'\''
    params.extend([scheduler_run_id] if scheduler_run_id is not None else [str(config_id), AGENT_JOB_TYPE, str(scheduled_at)])

    with get_db_conn() as conn:
        conn.execute(
            f"""
            UPDATE scheduler_runs
            SET {', '.join(assignments)}
            WHERE {predicate}
            """,
            tuple(params),
        )
        conn.commit()


def dca_was_dispatched(config_id, now, freq=None, config=None, *, connection=None):
    cfg = config or global_config.get_config_by_id(config_id) or {'dca_freq': freq or '1d'}
    slot = latest_dca_slot(cfg, now)
    if not slot:
        return False
    from backend.database import get_db_conn
    with nullcontext(connection) if connection is not None else get_db_conn() as conn:
        return bool(conn.execute('SELECT 1 FROM scheduler_runs WHERE config_id=%s AND job_type=%s AND scheduled_at>=%s AND scheduled_at<=%s',
                                (config_id, AGENT_JOB_TYPE, _scheduled_at(slot.astimezone(TZ_CN)), _scheduled_at(now.astimezone(TZ_CN)))).fetchone())


def is_time_to_run(config, now):
    mode = config.get("mode", "STRATEGY").upper()
    config_id = config.get("config_id")

    if mode == "SPOT_DCA":
        slot = latest_dca_slot(config, now)
        if slot is None:
            return False
        # Includes old releases that persisted the actual catch-up dispatch minute.
        return not dca_was_dispatched(config_id, now, config=config)
    from backend.utils.run_schedule import schedule_due
    if not schedule_due(config, now):
        return False
    last_run = _last_run_times.get(config_id)
    return not (last_run and last_run.replace(second=0, microsecond=0) == now.replace(second=0, microsecond=0))


def _get_current_price(mt, symbol: str) -> float:
    try:
        ticker = mt.exchange.fetch_ticker(symbol)
        return float(ticker.get("last") or 0)
    except Exception as exc:
        logger.warning(f"[Scheduler] fetch_ticker failed for {symbol}: {exc}")
        return 0.0


_strategy_snapshots = {}
_slow_due = 0
_external_configs = []


def _mock_active(conn, ids):
    return (
        {
            row[0]
            for row in conn.execute(
                """SELECT cid FROM unnest(%s::text[]) AS target(cid)
            WHERE EXISTS (SELECT 1 FROM mock_orders WHERE config_id=cid AND status='OPEN')
            OR EXISTS (SELECT 1 FROM mock_positions WHERE config_id=cid AND quantity>0)
            OR EXISTS (SELECT 1 FROM mock_exit_orders WHERE config_id=cid
                 AND status IN ('OPEN','WAITING_TRIGGER','PENDING','UNKNOWN'))""",
                (ids,),
            )
        }
        if ids
        else set()
    )


def _snapshot_strategy_equity(config, mt, detection=None):
    from backend.database import get_filled_mock_positions, get_mock_account, save_mock_equity_snapshot
    from backend.app.services.dashboard_observations import observe, revision

    cid, symbol = config['config_id'], config['symbol']
    balance = float(get_mock_account(cid, symbol).get('balance') or 0)
    filled = get_filled_mock_positions(cid, symbol)
    detection = detection or {}
    signature = (revision(config), balance, sorted((p['order_id'], p['amount'], p['price']) for p in filled))
    prior, last = _strategy_snapshots.get(cid, (None, 0))
    due = prior != signature or time.monotonic() - last >= 300 or detection.get('filled')
    stamp = detection.get('observed_at') or time.time()
    price = detection.get('mark_price') or (_get_current_price(mt, symbol) if due and filled and mt else 0)
    positions = []
    for p in filled:
        qty, entry = float(p['amount']), float(p['price'])
        long = 'BUY' in p['side'].upper()
        pnl = (price - entry) * qty * (1 if long else -1) if price > 0 else None
        positions.append(
            dict(
                side='LONG' if long else 'SHORT',
                amount=qty,
                entry_price=entry,
                mark_price=price or None,
                unrealized_pnl=pnl,
            )
        )
    if filled and not price:
        if prior != signature:
            observe(config, symbol, positions, stamp)
        return
    if due or filled:
        observe(config, symbol, positions, stamp)
    if due:
        save_mock_equity_snapshot(cid, symbol, balance, sum(p['unrealized_pnl'] for p in positions))
        _strategy_snapshots[cid] = signature, time.monotonic()


def _run_exclusive_maintenance(manager, config):
    """A failed book/receipt must not starve another symbol or recovery phase."""
    from backend.utils.position_management import ensure_managed, cleanup_previous_orders, recover_reservations
    if config.get('position_management_policy') == 'visible_first_claim':
        from backend.utils.position_management import discover_management_symbols, ensure_visible_management
        symbols = discover_management_symbols(manager.mt, config)
    else:
        symbols = list(dict.fromkeys(scope['symbol'] for scope in config.get('management_scopes') or []))
    for symbol in symbols:
        for phase, callback in (('recovery', recover_reservations), ('discovery', ensure_managed),
                                ('cleanup', cleanup_previous_orders)):
            key = (config['config_id'], symbol, phase)
            prior = _exclusive_maintenance_retry.get(key, {})
            if time.monotonic() < prior.get('next_at', 0):
                continue
            try:
                if phase == 'discovery' and config.get('position_management_policy') == 'visible_first_claim':
                    ensure_visible_management(manager.mt, symbol, discover=True)
                elif phase == 'recovery' and config.get('position_management_policy') == 'visible_first_claim':
                    from backend.utils.position_management import reconcile_visible_actions
                    reconcile_visible_actions(manager.config_id)
                    callback(manager, symbol)
                else:
                    callback(manager, symbol)
            except Exception as exc:
                failures = min(6, prior.get('failures', 0) + 1)
                _exclusive_maintenance_retry[key] = {'failures': failures,
                                                   'next_at': time.monotonic() + min(60, 30 * 2 ** (failures - 1))}
                # Signed URLs or exchange headers can occur in exception text.
                logger.warning('[PositionManagement] owner=%s symbol=%s phase=%s result=%s',
                               config['config_id'], symbol, phase, type(exc).__name__)
            else:
                _exclusive_maintenance_retry[key] = {'failures': 0, 'next_at': time.monotonic() + 30}


def run_config_maintenance(config):
    # The minute scheduler and protection monitor have different future maps.
    # Merge their work before accessing a cached mutable CCXT client.
    with _scheduler_lock:
        lock = _maintenance_run_locks.setdefault(config.get('config_id', 'unknown'), threading.Lock())
    if not lock.acquire(blocking=False):
        return
    try:
        return _run_config_maintenance(config)
    finally:
        lock.release()


def _run_config_maintenance(config):
    config_id = config.get("config_id", "unknown")
    symbol = config.get("symbol")
    mode = config.get("mode", "STRATEGY").upper()

    if not symbol and config.get('position_management_policy') != 'visible_first_claim':
        return

    if mode == "STRATEGY":
        from backend.database import get_db_conn
        with get_db_conn() as conn:
            active = _mock_active(conn,[config_id])
        if not active:
            _snapshot_strategy_equity(config,None)
            return
        mt, detect = None, {}
        try:
            mt = MarketTool(config_id=config_id)
            detect = mt.run_silent_sl_tp() or {}
            if detect.get("error"):
                logger.warning(
                    f"[SilentMonitor] {config_id} 检测异常: {detect.get('error')}"
                )
            elif detect.get("success") and detect.get("checked", 0) == 0:
                logger.debug(
                    f"[SilentMonitor] {config_id} {symbol}: 本次无可检测挂单"
                )
        except Exception as exc:
            logger.warning(f"[SilentMonitor] {config_id} 初始化/检测失败: {exc}")

        if mt is not None:
            try:
                _snapshot_strategy_equity(config, mt, detect)
            finally:
                _close_market_tool(mt)

    elif mode == "REAL":
        from backend.utils.position_protection import PositionProtection
        try:
            fingerprint = _config_fingerprint(config)
            ttl = positive_setting('SCHEDULER_CLIENT_TTL_SECONDS', 1800)
            cached = _protection_clients.get(config_id)
            if not cached or cached[0] != fingerprint or time.monotonic() - cached[1] > ttl:
                if cached:
                    cached[2].mt.close()
                cached = (fingerprint, time.monotonic(), PositionProtection(MarketTool(config_id=config_id)))
                _protection_clients[config_id] = cached
            if config.get('position_management_policy') in {'exclusive_scope', 'visible_first_claim'}:
                from backend.utils.independent_exits import IndependentExits
                manager = IndependentExits(cached[2].mt)
                _run_exclusive_maintenance(manager, config)
            page = cached[2].reconcile_plan_page(
                limit=positive_setting('RUNTIME_SCAN_BATCH_SIZE', 32),
                after_cursor=_protection_scan_progress.get(config_id, 0), respect_backoff=True)
            _protection_scan_progress[config_id] = page['next_cursor']
            results = page['results']
            from backend.utils.trade_operations import reconcile_pending_trade_operations
            reconcile_pending_trade_operations(config_id)
            for result in results:
                if result.get("error"):
                    logger.error(f"[PositionProtection] {config_id}: {result}")
        except Exception as exc:
            logger.error(f"[PositionProtection] {config_id} reconciliation failed: {exc}")

    elif mode == "SPOT_DCA":
        try:
            from backend.utils.position_management import management_status
            if config.get('position_management_policy') == 'visible_first_claim' and (config.get('enabled', True) or management_status(config_id)['scopes']):
                from backend.utils.position_management import discover_management_symbols, ensure_visible_management
                stock_tool = MarketTool(config_id=config_id)
                for stock_symbol in discover_management_symbols(stock_tool, config):
                    ensure_visible_management(stock_tool, stock_symbol, discover=True)
            from backend.app.services.dashboard_service import calculate_dca_stats

            if config.get('mcp_profile'):
                from backend.mcp.spot_orders import reconcile
                reconcile(config_id)

            if config.get('mcp_symbol_scope') == 'all':
                from backend.mcp.settings import runtime_symbols
                from backend.utils.spot_portfolio import MAX_SPOT_SYMBOLS
                by_quote = {}
                for owned_symbol in config.get('mcp_owned_symbols') or []:
                    by_quote.setdefault(owned_symbol.split('/')[1], []).append(owned_symbol)
                for symbols in by_quote.values():
                    for start in range(0, len(symbols), MAX_SPOT_SYMBOLS):
                        with runtime_symbols(config_id, symbols[start:start + MAX_SPOT_SYMBOLS]):
                            calculate_dca_stats(config_id)
            else:
                calculate_dca_stats(config_id)
        except Exception as exc:
            logger.warning(f"[DCA Sync] {config_id} order/stat sync failed: {exc}")


def run_config_agent(config, scheduled_at: str, *, queued_run=None):
    from backend.utils.task_stall import track_task
    with track_task(config.get('config_id', 'unknown'), scheduled_at) as observe_progress:
        return _run_config_agent(config, scheduled_at, queued_run=queued_run,
                                 observe_progress=observe_progress)


def _run_config_agent(config, scheduled_at: str, *, queued_run=None, observe_progress):
    config_id = config.get("config_id", "unknown")
    mode = config.get("mode", "STRATEGY").upper()
    logger.info(
        f"[{config_id}] started scheduled agent job ({mode}, scheduled_at={scheduled_at}, interval={config.get('run_interval', 'default')})"
    )
    run_fields = {'scheduler_run_id': queued_run['scheduler_run_id']} if queued_run else {}
    def progress(event):
        _mark_scheduler_progress(config_id, scheduled_at, event, **run_fields)
        observe_progress(event)
    _mark_scheduler_run(config_id, AGENT_JOB_TYPE, scheduled_at, "RUNNING", **run_fields)
    progress(
        {"phase": "preparing", "message": "正在准备市场、账户与历史上下文"},
    )
    try:
        from backend.app.services.news_triggers import trigger_message
        run_agent_for_config(
            config,
            **({'human_message': trigger_message(config)} if config.get('_news_event') else {}),
            progress_callback=progress,
            run_id=queued_run['run_id'] if queued_run else dca_cycle_id(config_id, TZ_CN.localize(datetime.fromisoformat(scheduled_at))),
        )
        from backend.agent.memory_updates import tick_memory_updates
        tick_memory_updates()
        progress(
            {"phase": "completed", "message": "任务执行完成"},
        )
        if queued_run:
            agent_queue.finish(queued_run['id'], _queue_owner, 'FINISHED')
        else:
            _mark_scheduler_run(config_id, AGENT_JOB_TYPE, scheduled_at, "FINISHED")
        logger.info(f"[{config_id}] finished scheduled agent job (scheduled_at={scheduled_at})")
    except Exception as exc:
        progress(
            {"phase": "failed", "message": str(exc)},
        )
        if queued_run:
            agent_queue.finish(queued_run['id'], _queue_owner, 'FAILED', type(exc).__name__)
        else:
            _mark_scheduler_run(config_id, AGENT_JOB_TYPE, scheduled_at, "FAILED", error=str(exc))
        logger.error(f"Error executing agent [{config_id}] scheduled_at={scheduled_at}: {exc}")


def _drop_finished_futures(running_map: dict[str, concurrent.futures.Future], label: str) -> None:
    with _scheduler_lock:
        finished_keys = [key for key, future in running_map.items() if future.done()]
        for key in finished_keys:
            future = running_map.pop(key)
            try:
                future.result()
            except Exception as exc:
                logger.error(f"[{key}] {label} worker failed: {exc}")


def _submit_maintenance(config) -> bool:
    config_id = str(config.get("config_id") or "unknown")
    with _scheduler_lock:
        existing = _running_maintenance_futures.get(config_id)
        if existing and not existing.done():
            logger.debug(f"[{config_id}] maintenance skip_due_to_running")
            return False
        try:
            future = submit_capacity(_get_maintenance_executor(), 'maintenance', run_config_maintenance,
                                     config, critical=True)
        except CapacityBusy:
            return False
        _running_maintenance_futures[config_id] = future
    logger.debug(f"[{config_id}] maintenance queued")
    return True


def _config_fingerprint(config: dict) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True, default=str).encode()).hexdigest()


def _close_market_tool(mt) -> None:
    close = getattr(mt, 'close', None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _get_execution_sync_client(config: dict):
    cid = config['config_id']
    fingerprint = _config_fingerprint(config)
    ttl = positive_setting('SCHEDULER_CLIENT_TTL_SECONDS', 1800)
    stale_mt = None
    with _scheduler_lock:
        cached = _execution_sync_clients.get(cid)
        if cached and cached[0] == fingerprint and cached[3] is MarketTool and time.monotonic() - cached[1] < ttl:
            return cached[2]
        if cached:
            stale_mt = cached[2]
    if stale_mt is not None:
        _close_market_tool(stale_mt)
    mt = MarketTool(config_id=cid)
    with _scheduler_lock:
        _execution_sync_clients[cid] = (fingerprint, time.monotonic(), mt, MarketTool)
    return mt


def _evict_execution_sync_client(config_id: str) -> None:
    with _scheduler_lock:
        cached = _execution_sync_clients.pop(config_id, None)
    if cached:
        _close_market_tool(cached[2])


def _submit_execution_sync(config):
    """Separate worker pool: history catch-up must never delay protective exits."""
    global _execution_sync_executor
    if str(config.get('mode') or '').upper() != 'REAL':
        return
    cid = config['config_id']
    sync_interval = positive_setting('SCHEDULER_EXECUTION_SYNC_SECONDS', 60)
    with _scheduler_lock:
        current = _execution_sync_futures.get(cid)
        if current and not current.done():
            return
        if time.monotonic() - _execution_sync_last.get(cid, 0) < sync_interval:
            return
        _execution_sync_last[cid] = time.monotonic()
        if _execution_sync_executor is None:
            _execution_sync_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix='execution-sync')
        try:
            _execution_sync_futures[cid] = submit_capacity(
                _execution_sync_executor, 'recovery', _sync_execution, dict(config), critical=True)
        except CapacityBusy:
            return


def _sync_execution(config):
    from backend.utils.execution_ledger import ExecutionLedger
    cid = config['config_id']
    try:
        mt = _get_execution_sync_client(config)
        from backend.utils.execution_stream import ensure_stream
        from backend.utils.execution_metrics import update_post_exit
        symbols = config.get('mcp_owned_symbols') if config.get('mcp_symbol_scope') == 'all' else [config['symbol']]
        for symbol in symbols or []:
            try:
                ensure_stream(mt, symbol=symbol)
                ledger = ExecutionLedger(mt.exchange, cid, symbol)
                # Account/symbol fills do not require a task owner. Persist them
                # even while historical task attribution is still catching up.
                result = ledger.sync(require_index=False)
                ledger.index_saved_plans()
                try:
                    ledger.reconcile_conditional_children()
                except Exception as child_exc:
                    logger.warning(f"[ExecutionSync] {cid} {symbol} child-link: {child_exc}")
                if ledger.index_state.get('complete'):
                    from backend.utils.execution_history_work import drain_scope_history
                    drain_scope_history(ledger.scope, ledger.symbol)
                update_post_exit(mt.exchange, ledger.scope, ledger.symbol)
                if result.get('error'):
                    logger.warning(f"[ExecutionSync] {cid} {symbol}: {result['error']}")
            except Exception as exc:
                logger.warning(f"[ExecutionSync] {cid} {symbol}: {exc}")
        try:
            from backend.utils.real_returns import sync_binance_cashflows
            flow_sync = sync_binance_cashflows(mt.exchange, cid)
            if flow_sync.get('error'):
                logger.warning('[CashflowSync] %s: %s', cid, flow_sync['error'])
        except Exception as exc:
            logger.warning('[CashflowSync] %s: %s', cid, type(exc).__name__)
    except Exception as exc:
        _evict_execution_sync_client(cid)
        logger.warning(f"[ExecutionSync] {cid}: {exc}")


def _submit_agent(config, scheduled_at: str) -> bool:
    """Persist a trigger even when its task or every execution slot is busy."""
    config_id = str(config.get('config_id') or 'unknown')
    slot = TZ_CN.localize(datetime.fromisoformat(scheduled_at))
    run_id = dca_cycle_id(config_id, slot)
    accepted = agent_queue.enqueue(config_id, run_id, 'dca' if config.get('mode') == 'SPOT_DCA' else 'scheduled',
                                   scheduled_at, run_id)
    if accepted:
        _queue_wakeup.set()
    return accepted


def _run_queued_agent(item, lease):
    lease.mark_started()
    token = current_capacity.set(lease)
    try:
        started = agent_queue.start_claimed(item['id'], _queue_owner)
        if started is not None:
            config, queued_run = started
            global_config.reload_config()
            run_config_agent(config, queued_run['scheduled_at'], queued_run=queued_run)
    except Exception as exc:
        # A started round must never return to QUEUED and ask a fresh model to
        # repeat possibly submitted actions. The original trade ledger recovers.
        agent_queue.finish(item['id'], _queue_owner, 'FAILED', type(exc).__name__)
        agent_queue.release_claim(item['id'], _queue_owner)
        logger.error('Queued agent worker failed: %s', type(exc).__name__)
    finally:
        current_capacity.reset(token)
        lease.release()
        _queue_wakeup.set()


def dispatch_agent_queue() -> int:
    """Read one oldest eligible row at a time; never load the backlog into RAM."""
    _drop_finished_futures(_running_agent_futures, 'agent')
    dispatched = 0
    while True:
        with _scheduler_lock:
            if sum(not f.done() for f in _running_agent_futures.values()) >= _scheduler_max_workers():
                break
        try:
            manager = get_capacity_manager()
            lease = manager.acquire('agent', timeout=0)
        except CapacityBusy:
            if hasattr(manager,'wake_agent_on_release'):
                manager.wake_agent_on_release(_queue_wakeup)
            break
        try:
            item = agent_queue.claim_next(_queue_owner)
        except BaseException:
            lease.release()
            raise
        if not item:
            lease.release()
            break
        try:
            future = _get_agent_executor().submit(_run_queued_agent, item, lease)
        except BaseException:
            agent_queue.release_claim(item['id'], _queue_owner)
            lease.release()
            raise
        with _scheduler_lock:
            _running_agent_futures[item['config_id']] = future
        def completed(done, queued=item, ticket=lease):
            try:
                if done.cancelled():
                    agent_queue.release_claim(queued['id'], _queue_owner)
            finally:
                if done.cancelled():
                    ticket.release()
                _queue_wakeup.set()
        future.add_done_callback(completed)
        dispatched += 1
    return dispatched


def _start_agent_queue():
    global _queue_thread
    if _queue_thread and _queue_thread.is_alive():
        return
    def drain():
        while True:
            _queue_wakeup.clear()
            try:
                dispatch_agent_queue()
            except Exception as exc:
                logger.error('Agent queue dispatch unavailable: %s', type(exc).__name__)
            _queue_wakeup.wait(positive_setting('SCHEDULER_QUEUE_POLL_SECONDS', 60))
    _queue_thread = threading.Thread(target=drain, name='agent-queue', daemon=True)
    _queue_thread.start()


def wait_until_next_minute():
    now = datetime.now().astimezone(TZ_CN)
    sleep_seconds = 60 - now.second - (now.microsecond / 1000000.0)
    if sleep_seconds > 0:
        time.sleep(sleep_seconds)


def job(now: datetime | None = None):
    global _last_heartbeat_key, _dispatch_cursor
    now = now or datetime.now(TZ_CN)
    scheduled_at = _scheduled_at(now)

    from backend.utils.task_stall import warn_stalled_tasks
    warn_stalled_tasks(logger)

    global_config.reload_config()
    sync_langsmith_environment()
    configs = global_config.get_all_symbol_configs()
    active_configs = [c for c in configs if c.get("enabled", True)]
    if active_configs:
        index = _dispatch_cursor % len(active_configs)
        active_configs = active_configs[index:] + active_configs[:index]
        _dispatch_cursor += 1

    _drop_finished_futures(_running_agent_futures, "agent")
    _drop_finished_futures(_running_maintenance_futures, "maintenance")
    _drop_finished_futures(_execution_sync_futures, 'execution-sync')

    if not active_configs:
        return {"active": 0, "maintenance_queued": 0, "agent_queued": 0, "agent_due": 0}

    maintenance_queued = 0
    agent_due = 0
    agent_queued = 0

    for config in active_configs:
        _submit_execution_sync(config)
        if _submit_maintenance(config):
            maintenance_queued += 1

        if is_time_to_run(config, now):
            config_id = config.get("config_id", "unknown")
            mode = str(config.get("mode", "STRATEGY")).upper()
            agent_due += 1
            logger.info(
                f"[{config_id}] due detected ({mode}, scheduled_at={scheduled_at}, interval={config.get('run_interval', 'default')})"
            )
            slot = latest_dca_slot(config, now) if mode == 'SPOT_DCA' else None
            dispatch_at = _scheduled_at(slot.astimezone(TZ_CN)) if slot else scheduled_at
            if _submit_agent(config, dispatch_at):
                _last_run_times[config_id] = now
                agent_queued += 1

    try:
        from backend.app.services.news_triggers import dispatch_news
        news_count = dispatch_news(active_configs, now=now)
        agent_queued += news_count
        if news_count and not _queue_wakeup.is_set():
            _queue_wakeup.set()
    except Exception as exc:
        logger.warning('News dispatch unavailable: %s', type(exc).__name__)

    heartbeat_key = now.strftime("%Y-%m-%d %H:%M")
    if now.minute % 10 == 0 and heartbeat_key != _last_heartbeat_key:
        _last_heartbeat_key = heartbeat_key
        with _scheduler_lock:
            active_agent_jobs = sum(1 for future in _running_agent_futures.values() if not future.done())
            active_maintenance_jobs = sum(1 for future in _running_maintenance_futures.values() if not future.done())
        logger.info(
            "[SchedulerHeartbeat] alive "
            f"active_configs={len(active_configs)} active_agent_jobs={active_agent_jobs} "
            f"active_maintenance_jobs={active_maintenance_jobs} due={agent_due} queued={agent_queued}"
        )

    return {
        "active": len(active_configs),
        "maintenance_queued": maintenance_queued,
        "agent_due": agent_due,
        "agent_queued": agent_queued,
    }


def tick_shared_services():
    """Each service owns its nonblocking cadence and durable retry state."""
    for module_name, function_name in (
        ('backend.app.services.log_service', 'tick_log_cleanup'),
        ('backend.app.services.news_service', 'tick_news_pipeline'),
        ('backend.app.services.pricing_service', 'tick_price_sync'),
        ('backend.agent.memory_updates', 'tick_memory_updates'),
    ):
        try:
            import importlib
            getattr(importlib.import_module(module_name), function_name)()
        except Exception as exc:
            logger.warning('Background service %s failed: %s', function_name, exc)


def run_scheduler_forever():
    # The same shared-volume lock prevents another scheduler from declaring a
    # still-live worker interrupted. It is released only on process exit.
    from backend.utils.management_lock import scope_file_lock
    with scope_file_lock('scheduler-runtime', 'agent-queue', 'leader'):
        _run_scheduler_forever()


def _run_scheduler_forever():
    from backend.utils.deployment_mode import maintenance_enabled
    if maintenance_enabled():
        raise RuntimeError('Scheduler is disabled during deployment maintenance')
    from backend.utils.resource_diagnostics import start_resource_collector
    start_resource_collector('scheduler')
    logger.info(f"[System] scheduler loop started (max_workers={_scheduler_max_workers()})")

    try:
        init_db()
        logger.info("Database initialized for scheduler")
    except Exception as e:
        logger.error("Database initialization failed in scheduler")
        raise

    global_config.reload_config()
    agent_queue.recover_after_restart()
    _start_agent_queue()
    _start_protection_monitor()

    while True:
        try:
            wait_until_next_minute()

            # Another process can re-enable this scheduler while it is paused.
            if datetime.now().minute % 5 == 0:
                global_config.reload_config()

            tick_shared_services()

            if not global_config.enable_scheduler:
                if datetime.now().minute % 10 == 0:
                    logger.info("Scheduler disabled globally, waiting...")
                continue

            job()

        except Exception as e:
            logger.error(f"Scheduler loop error: {e}")
            time.sleep(10)


def scheduler_should_run() -> bool:
    return bool(getattr(global_config, "enable_scheduler", True))


def protection_tick():
    """Only persisted live plans need exchange polling; disabled agents still get protection."""
    global _protection_executor, _plan_scan_cursor, _recent_plan_scan_cursor, _slow_due, _external_configs
    now = time.monotonic()
    slow = now >= _slow_due
    local = global_config.get_all_symbol_configs()
    was_paging = bool(_plan_scan_cursor)
    from backend.database import get_db_conn
    with get_db_conn() as conn:
        page_size = positive_setting('RUNTIME_SCAN_BATCH_SIZE', 32)
        from backend.utils.protection_scan import active_plan_page, recent_completed_page
        references = active_plan_page(conn, after_cursor=_plan_scan_cursor, limit=page_size)
        conn.commit()
        _plan_scan_cursor = references[-1]['rowid'] if len(references) == page_size else 0
        rows = references
        completed = []
        if slow or _recent_plan_scan_cursor != (0,0):
            completed = recent_completed_page(conn, since=time.time() - 86400,
                                              after_cursor=_recent_plan_scan_cursor, limit=page_size)
            _recent_plan_scan_cursor = (completed[-1]['updated_at'], completed[-1]['plan_rowid']) if len(completed) == page_size else (0, 0)
        mock_ids = _mock_active(conn,[cfg['config_id'] for cfg in local if cfg.get('mode')=='STRATEGY'
                                and not cfg.get('enabled',True)]) if slow else set()
    ids = {row['config_id'] for row in rows if row['state'] != 'DONE'}
    from backend.mcp.settings import maintenance_profiles
    try:
        if slow:
            _external_configs = maintenance_profiles()
        external_configs = _external_configs
    except Exception as exc:
        logger.error('Cannot load external maintenance profiles: %s', exc)
        external_configs = _external_configs
    # MCP profiles never enter the decision scheduler, but their owned spot
    # orders still need reconciliation after submission or while paused.
    for cfg in external_configs:
        config_id = cfg['config_id']
        if (cfg.get('mode') == 'SPOT_DCA'
                and time.monotonic() - _mcp_spot_maintenance_at.get(config_id, -60) >= 60
                and _submit_maintenance(cfg)):
            _mcp_spot_maintenance_at[config_id] = time.monotonic()
    configs = {cfg['config_id']: cfg for cfg in [*local, *external_configs] if cfg}
    from backend.utils.position_management import management_status
    ids.update(cid for cid, cfg in configs.items()
               if cfg.get('mode', '').upper() == 'REAL'
               and (cfg.get('position_management_policy') == 'exclusive_scope'
                    or cfg.get('position_management_policy') == 'visible_first_claim'
                    and (cfg.get('enabled', True) or management_status(cid)['scopes'])))
    # Data accounting continues for recently active plans even when decision making
    # is disabled, including fills that arrive after protective cleanup.
    recent = {row['config_id'] for row in completed}
    recent.update(row['config_id'] for row in rows if (row['updated_at'] or 0) > time.time() - 86400)
    for cfg in configs.values():
        if cfg.get('mode', '').upper() == 'REAL' and (cfg.get('enabled', True) or cfg['config_id'] in ids | recent):
            _submit_execution_sync(cfg)
    from backend.utils.execution_stream import stop_unused_streams
    if slow:
        stop_unused_streams()
    if _protection_executor is None:
        _protection_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix='position-protection')
    _drop_finished_futures(_protection_futures, 'protection')
    for config_id in ids:
        if config_id in _protection_futures:
            continue
        cfg = configs.get(config_id)
        if not cfg or cfg.get('mode', '').upper() != 'REAL':
            logger.error(f'[PositionProtection] {config_id}: live plan has no REAL exchange configuration; manual attention required')
            continue
        try:
            _protection_futures[config_id] = submit_capacity(
                _protection_executor, 'maintenance', run_config_maintenance, cfg, critical=True)
        except CapacityBusy:
            continue
    # Decision scheduling may be disabled while a simulated position still needs
    # entry/exit reconciliation. Reuse the same in-flight guard as live plans.
    for config_id in mock_ids:
        if config_id in _protection_futures:
            continue
        cfg = configs.get(config_id)
        if (cfg and cfg.get('mode', '').upper() == 'STRATEGY' and not cfg.get('enabled', True)
                and time.monotonic() - _disabled_mock_maintenance_at.get(config_id, -60) >= 60):
            try:
                _protection_futures[config_id] = submit_capacity(
                    _protection_executor, 'maintenance', run_config_maintenance, cfg, critical=True)
                _disabled_mock_maintenance_at[config_id] = time.monotonic()
            except CapacityBusy:
                slow = False
                continue
    if slow:
        _retire_scheduler_clients(configs)
        _slow_due = now + 60
    _tick_background_receipts()
    return bool(ids or was_paging or _plan_scan_cursor or _recent_plan_scan_cursor != (0,0))


def _retire_scheduler_clients(configs):
    from backend.mcp.exchange_runtime import retire_runtime_caches
    for cid, cached in list(_protection_clients.items()):
        if cid not in configs:
            lock = _maintenance_run_locks.setdefault(cid, threading.Lock())
            if lock.acquire(blocking=False):
                try:
                    if cached[2].mt.close():
                        _protection_clients.pop(cid, None)
                finally:
                    lock.release()
    with _scheduler_lock:
        for cid in list(_execution_sync_clients):
            if cid in configs:
                continue
            future = _execution_sync_futures.get(cid)
            if future and not future.done():
                continue
            cached = _execution_sync_clients.pop(cid, None)
            if cached:
                _close_market_tool(cached[2])
    retire_runtime_caches()
    for mapping in (_strategy_snapshots, _maintenance_run_locks, _protection_scan_progress, _execution_sync_last,
                    _disabled_mock_maintenance_at, _mcp_spot_maintenance_at, _last_run_times):
        for cid in set(mapping) - set(configs):
            lock = _maintenance_run_locks.get(cid)
            if cid not in _protection_clients and (not lock or not lock.locked()):
                mapping.pop(cid, None)
    _drop_finished_futures(_execution_sync_futures, 'execution-sync')
    for key in list(_exclusive_maintenance_retry):
        if key[0] not in configs:
            _exclusive_maintenance_retry.pop(key, None)


def _receipt_backlog(report):
    return report.get('next_cursor') or report.get('mcp', {}).get('next_cursor')


def _wake_receipt_backlog(future):
    if not future.cancelled() and future.exception() is None and _receipt_backlog(future.result()):
        from backend.utils.protection_scan import monitor_wakeup
        monitor_wakeup.set()


def _tick_background_receipts():
    global _background_receipt_future, _background_receipt_cursor, _background_receipt_last_at
    if _background_receipt_future is not None:
        if not _background_receipt_future.done():
            return
        try:
            report = _background_receipt_future.result()
            _background_receipt_cursor = _receipt_backlog(report)
        except Exception as exc:
            _background_receipt_cursor = None
            logger.warning('Background receipt verification failed: %s', type(exc).__name__)
        _background_receipt_future = None
    if not _background_receipt_cursor:
        poll_interval = positive_setting('SCHEDULER_RECEIPT_POLL_SECONDS', 15)
        if time.monotonic() - _background_receipt_last_at < poll_interval:
            return
    from backend.utils import trade_operations
    callback = getattr(trade_operations, 'reconcile_background_receipts', None)
    if callback is None:
        return
    try:
        _background_receipt_future = submit_capacity(
            _get_maintenance_executor(), 'recovery', callback, critical=True,
            limit=positive_setting('RUNTIME_SCAN_BATCH_SIZE', 32), after_cursor=_background_receipt_cursor)
        if isinstance(_background_receipt_future, concurrent.futures.Future):
            _background_receipt_future.add_done_callback(_wake_receipt_backlog)
        _background_receipt_last_at = time.monotonic()
    except CapacityBusy:
        _background_receipt_future = None


def _start_protection_monitor():
    global _protection_thread
    if _protection_thread and _protection_thread.is_alive():
        return
    def monitor():
        from backend.utils.protection_scan import plan_wakeup, monitor_wakeup
        deadline = 0
        while True:
            monitor_wakeup.clear()
            try:
                if plan_wakeup.is_set() or time.monotonic() >= deadline:
                    plan_wakeup.clear()
                    active = bool(protection_tick())
                    delay = (positive_setting('SCHEDULER_PROTECTION_ACTIVE_SECONDS', 5) if active
                             else positive_setting('SCHEDULER_PROTECTION_IDLE_SECONDS', 30))
                    deadline = time.monotonic() + delay
                else:
                    _tick_background_receipts()
            except Exception as exc:
                logger.error('Protection monitor failed: %s', type(exc).__name__)
                deadline = time.monotonic() + 5
            monitor_wakeup.wait(min(max(0, deadline-time.monotonic()),
                                    positive_setting('SCHEDULER_RECEIPT_POLL_SECONDS',15)))
    _protection_thread = threading.Thread(target=monitor, name='protection-monitor', daemon=True)
    _protection_thread.start()


if __name__ == "__main__":
    from backend.storage import close_pool
    from backend.storage.checkpoints import close_checkpoints
    try:
        run_scheduler_forever()
    finally:
        close_checkpoints()
        close_pool()
