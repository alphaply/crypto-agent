"""Durable tool-call receipts: uncertain exchange writes are never blindly replayed."""
from __future__ import annotations
from backend.storage import lock_scope

from contextvars import ContextVar
import hashlib
import json
import math
import time
import uuid

current_operation_id: ContextVar[str | None] = ContextVar("trade_operation_id", default=None)
financial_ack_only: ContextVar[bool] = ContextVar('financial_ack_only', default=False)


def reconcile_background_receipts(*, limit=32, after_cursor=None):
    from backend.utils.background_receipts import reconcile
    return reconcile(limit=limit, after_cursor=after_cursor)


def _operation_matches(candidate: str | None, operation_id: str) -> bool:
    return bool(candidate) and (candidate == operation_id or str(candidate).startswith(operation_id + ':'))


def _same_symbol(left: str, right: str) -> bool:
    def normalized(value):
        value = str(value or '').upper()
        return value if ':' in value else value + ':' + value.split('/')[-1]
    return normalized(left) == normalized(right)


def _decode_receipt(value):
    for _ in range(3):
        if not isinstance(value, str):
            break
        try:
            value, _ = json.JSONDecoder().raw_decode(value.lstrip())
        except (ValueError, TypeError):
            break
    return value


def _merge_reconciled_result(row, observed: list[dict], request):
    """Recover only matching logical items, keeping every previously recorded outcome."""
    previous = _decode_receipt(row['result'])
    original = previous if isinstance(previous, dict) else {}
    stored_items = original.get('results')
    payload = request.get('args', request) if isinstance(request, dict) else {}
    requested_items = next((payload[key] for key in ('actions', 'orders') if isinstance(payload.get(key), list)), None)
    expected = len(requested_items) if requested_items is not None else 1
    if isinstance(stored_items, list):
        expected = max(expected, len(stored_items))
    items = []
    changed = False
    for index in range(expected):
        stored = stored_items[index] if isinstance(stored_items, list) and index < len(stored_items) else None
        item = dict(stored) if isinstance(stored, dict) else {'index': index, 'status': 'unknown'}
        if stored is not None and not isinstance(stored, dict):
            item['result'] = stored
        if tool_result_status(item) not in {'unknown'}:
            # Never turn an explicit failed / not_executed / successful result into a different outcome.
            items.append(item)
            continue
        if requested_items is not None and index < len(requested_items) and isinstance(requested_items[index], dict) and requested_items[index].get('action') is not None:
            item.setdefault('action', requested_items[index]['action'])
        child_id = f"{row['operation_id']}:{item.get('index', index)}"
        evidence = [record for record in observed if _operation_matches(record.get('operation_id'), child_id)]
        if expected == 1:
            evidence = observed
        if evidence and request is not None:
            recovered_status = tool_result_status(evidence)
            if recovered_status != 'unknown':
                original_item = dict(item)
                item = {key: value for key, value in item.items() if key not in {'status', 'error', 'result', 'results', 'pending'}}
                item.update(status=recovered_status, reconciled=True, previous_result=original_item,
                            result={'status': recovered_status, 'results': evidence, 'reconciled': True})
                changed = True
        items.append(item)
    statuses = [tool_result_status(item) for item in items]
    incomplete = any(item.get('status') == 'not_executed' for item in items)
    if request is None or 'unknown' in statuses:
        status = 'unknown'
    elif 'failed' in statuses:
        status = 'failed'
    elif incomplete:
        status = 'partial'
    else:
        status = 'submitted' if 'submitted' in statuses else 'completed'
    result = dict(original)
    if previous is not None:
        result.setdefault('original_result', previous)
    # Old exception text is historical evidence, not the current execution status.
    result.pop('error', None)
    result.pop('pending', None)
    partial = incomplete or status == 'unknown' or ('failed' in statuses and any(value in {'completed', 'submitted'} for value in statuses))
    result.update(status=status, operation_id=row['operation_id'], reconciled=changed,
                  partial_execution=partial, results=items,
                  reconciliation_evidence=observed,
                  message='逐项核验已提交动作；保留失败及未执行项，未执行动作没有重放，缺失证据仍待核验。')
    if request is None:
        result['request_metadata_missing'] = True
    return result


def _reconciled_receipt(conn, row):
    """Resolve a lost acknowledgement only from durable native execution evidence."""
    tables = {item[0] for item in conn.execute("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname=current_schema()")}
    if 'trade_operation_requests' in tables:
        saved_request = conn.execute('SELECT request_json FROM trade_operation_requests WHERE config_id=%s AND operation_id=%s',
                                     (row['config_id'], row['operation_id'])).fetchone()
        if saved_request and json.loads(saved_request['request_json']).get('contract_version') == 3:
            # v3 mappings may contain bounded hashed child IDs and mode-specific
            # receipts. Only its versioned query may rebuild those parents.
            return None
        if saved_request and json.loads(saved_request['request_json']).get('tool') == 'adopt_position_real':
            from backend.utils.position_adoption import find_adoption_receipt
            receipt = find_adoption_receipt(row['config_id'], row['operation_id'], row['symbol'])
            if receipt is not None:
                result = {**receipt, 'reconciled': True}
                conn.execute('UPDATE trade_action_runs SET status=%s,result=%s,updated_at=%s WHERE config_id=%s AND operation_id=%s',
                             ('completed', json.dumps(result, ensure_ascii=False), time.time(), row['config_id'], row['operation_id']))
                return result
    observed = []
    if {'spot_budget_reservations', 'orders', 'spot_order_fills'} <= tables:
        records = conn.execute('''SELECT DISTINCT r.operation_id,r.symbol,r.order_id,o.amount,o.entry_price,
                f.status,f.filled_qty,f.filled_cost,f.avg_fill_price
            FROM spot_budget_reservations r JOIN orders o ON o.config_id=r.config_id
                AND o.symbol=r.symbol AND o.order_id=r.order_id
            JOIN spot_order_fills f ON f.config_id=r.config_id AND f.symbol=r.symbol AND f.order_id=r.order_id
            WHERE r.config_id=%s AND r.status='submitted' AND o.trade_mode='SPOT_DCA'
                AND COALESCE(o.event_type,'ORDER_CREATED')='ORDER_CREATED'
                AND UPPER(o.side) IN ('BUY','BUY_LIMIT')''', (row['config_id'],)).fetchall()
        for record in records:
            if not _operation_matches(record['operation_id'], row['operation_id']):
                continue
            status = str(record['status'] or '').lower()
            values = [float(record[key] or 0) for key in ('filled_qty', 'filled_cost', 'avg_fill_price')]
            if (status not in {'open', 'partial', 'partially_filled', 'filled', 'closed', 'canceled', 'cancelled', 'expired', 'rejected'}
                    or any(not math.isfinite(value) or value < 0 for value in values)
                    or (values[0] > 0 and values[1] <= 0 and values[2] <= 0)):
                continue
            observed.append({'operation_id': record['operation_id'], 'symbol': record['symbol'],
                'id': record['order_id'], 'amount': record['amount'], 'price': record['entry_price'],
                'filled': values[0], 'cost': values[1],
                'status': 'open' if status in {'partial', 'partially_filled'} else status})
    if 'real_protection_plans' in tables:
        plans = conn.execute('SELECT symbol,payload FROM real_protection_plans WHERE config_id=%s', (row['config_id'],)).fetchall()
        for stored in plans:
            if not _same_symbol(stored['symbol'], row['symbol']):
                continue
            try:
                plan = json.loads(stored['payload'])
                records = plan.get('entries', []) + plan.get('exits', []) + plan.get('legs', [])
                if plan.get('exit_order'):
                    records.append(plan['exit_order'])
                for record in records:
                    operation_fields = [record.get(key) for key in ('operation_id', 'cancel_operation_id', 'last_operation_id')]
                    details = [record.get(key) for key in ('amendment', 'replacement') if isinstance(record.get(key), dict)]
                    matching_details = [item for item in details if _operation_matches(item.get('operation_id'), row['operation_id'])]
                    if not any(_operation_matches(value, row['operation_id']) for value in operation_fields) and not matching_details:
                        continue
                    # A known order ID alone is not proof the requested cancel/amend succeeded.
                    independent_pending = plan.get('execution_mode') == 'independent_exits' and (
                        plan.get('state') == 'EXITING' or plan.get('unobserved_entry_fills') or plan.get('cleanup_fill_unseen'))
                    if (plan.get('error') or independent_pending or record.get('fill_pending')
                            or any(item.get('state') == 'pending' for item in details) or record.get('replacement')):
                        return None
                    status = str(record.get('status') or '').lower()
                    if _operation_matches(record.get('cancel_operation_id'), row['operation_id']) and status not in {'canceled', 'cancelled', 'closed', 'filled', 'expired', 'rejected'}:
                        return None
                    if not record.get('id') or status not in {'open', 'waiting_trigger', 'triggered', 'partially_filled', 'closed', 'filled', 'canceled', 'cancelled', 'expired', 'rejected'}:
                        return None
                    if matching_details:
                        detail_statuses = {item.get('state') for item in matching_details}
                        if not detail_statuses <= {'confirmed', 'unchanged', 'rejected'}:
                            return None
                        status = 'rejected' if 'rejected' in detail_statuses else 'confirmed'
                    replacement_error = record.get('replacement_error') if _operation_matches(record.get('last_operation_id'), row['operation_id']) else None
                    if replacement_error:
                        status = 'rejected'
                    evidence_ids = [detail.get('operation_id') for detail in matching_details] + list(reversed(operation_fields))
                    evidence_id = next(value for value in evidence_ids if _operation_matches(value, row['operation_id']))
                    from backend.utils.exit_orders import canonical_order_type, order_reference, observed_order_status
                    verified_fill = record.get('filled') if record.get('fill_verified', True) else None
                    actual_amount = record.get('execution_amount', record.get('submission_amount')) if record.get('quantity_mode') == 'all' else record.get('amount')
                    actual_remaining = max(float(actual_amount) - float(verified_fill), 0) if actual_amount is not None and verified_fill is not None else None
                    version = record.get('contract_version', 1)
                    factor = plan.get('contract_size') if version == 2 else 1
                    factor = float(factor) if isinstance(factor, (int, float)) and math.isfinite(factor) and factor > 0 else None
                    def quantity(value):
                        return float(value) * factor if value is not None and factor is not None else None
                    observed.append({
                        'id': record['id'], 'status': status, 'operation_id': evidence_id,
                        'order_id': order_reference(record) if record.get('contract_version') == 2 else str(record['id']),
                        'order_status': observed_order_status(record), 'contract_version': record.get('contract_version', 1),
                        'order_type': canonical_order_type(record), 'quantity_mode': record.get('quantity_mode', 'fixed'),
                        'resolved_amount': record.get('resolved_amount'),
                        'parent_order_id': order_reference(record, current=False) if record.get('execution_order_id') else None,
                        'side': plan.get('side'), 'exit_type': record.get('exit_type'),
                        'price': record.get('price'), 'trigger_price': record.get('trigger_price'),
                        'amount': None if record.get('quantity_mode') == 'all' else quantity(record.get('amount')),
                        'filled': quantity(verified_fill), 'filled_amount': quantity(verified_fill),
                        'actual_remaining': quantity(actual_remaining),
                        'remaining': None if record.get('quantity_mode') == 'all' else quantity(actual_remaining),
                        'quantity_unit': 'base' if version == 2 else 'contracts',
                        **({'error': replacement_error} if replacement_error else {}),
                    })
            except (ValueError, TypeError, AttributeError):
                # Corrupt local evidence must never authorize a replay or report success.
                return None
    if 'mock_trade_operations' in tables:
        records = conn.execute('SELECT operation_id,symbol,result FROM mock_trade_operations WHERE config_id=%s', (row['config_id'],)).fetchall()
        for record in records:
            if _operation_matches(record['operation_id'], row['operation_id']) and _same_symbol(record['symbol'], row['symbol']):
                try:
                    recovered = json.loads(record['result'])
                    if not isinstance(recovered, dict):
                        return None
                    observed.append({**recovered, 'operation_id': record['operation_id']})
                except (ValueError, TypeError):
                    return None
    if not observed:
        return None
    metadata = conn.execute('SELECT request_json FROM trade_operation_requests WHERE config_id=%s AND operation_id=%s',
                            (row['config_id'], row['operation_id'])).fetchone() if 'trade_operation_requests' in tables else None
    request = json.loads(metadata['request_json']) if metadata else None
    result = _merge_reconciled_result(row, observed, request)
    status = tool_result_status(result)
    from backend.utils.trade_evidence import append_receipt
    append_receipt(conn, row['config_id'], row['operation_id'], result)
    conn.execute('UPDATE trade_action_runs SET status=%s,result=%s,updated_at=%s WHERE config_id=%s AND operation_id=%s',
                 (status, json.dumps(result, ensure_ascii=False), time.time(), row['config_id'], row['operation_id']))
    return result


def reconcile_pending_trade_operations(config_id: str, *, operation_id: str | None = None) -> int:
    """Refresh uncertain receipts from local evidence; never call an exchange or tool."""
    from backend import database
    filter_sql = ' AND r.operation_id=%s' if operation_id else ''
    filters = (config_id, operation_id) if operation_id else (config_id,)
    with database.get_db_conn() as conn:
        if not conn.execute("SELECT 1 FROM pg_catalog.pg_tables WHERE schemaname=current_schema() AND tablename='trade_action_runs'").fetchone():
            return 0
        versioned = conn.execute('SELECT r.operation_id,r.symbol,r.result,r.status FROM trade_action_runs r '
                                 'JOIN trade_operation_requests q ON q.config_id=r.config_id AND q.operation_id=r.operation_id '
                                 'WHERE r.config_id=%s AND (q.request_json::jsonb->>\'contract_version\')=\'3\'' + filter_sql + ' LIMIT 128', filters).fetchall() if conn.execute(
                                     "SELECT 1 FROM pg_catalog.pg_tables WHERE schemaname=current_schema() AND tablename='trade_operation_requests'").fetchone() else []
    v3_ids = {row['operation_id'] for row in versioned}
    versioned_count = 0
    from backend.agent.unified_trading import query_unified_operation
    for row in versioned:
        if row['status'] in {'unknown', 'pending', 'running', 'submitted'}:
            result = query_unified_operation(config_id, row['symbol'], row['operation_id'], read_exchange=False)
            versioned_count += result != _decode_receipt(row['result'])
    if is_independent_real(config_id):
        with database.get_db_conn() as conn:
            rows = conn.execute('SELECT r.operation_id,r.symbol,r.result FROM trade_action_runs r WHERE r.config_id=%s' + filter_sql + ' LIMIT 128', filters).fetchall()
        count = versioned_count
        for row in rows:
            if row['operation_id'] in v3_ids:
                continue
            with database.get_db_conn() as conn:
                scoped = has_scoped_evidence(conn, config_id, row['operation_id'])
                if not scoped:
                    full = conn.execute('SELECT * FROM trade_action_runs WHERE config_id=%s AND operation_id=%s',
                                        (config_id, row['operation_id'])).fetchone()
                    if full['status'] in {'running', 'pending', 'unknown'} and _reconciled_receipt(conn, full) is not None:
                        count += 1
                    conn.commit()
            if scoped:
                result = refresh_operation_receipt(config_id, row['symbol'], row['operation_id'], row['result'], read_exchange=False)
                count += result != _decode_receipt(row['result'])
        return count
    count = versioned_count
    with database.get_db_conn() as conn:
        if not conn.execute("SELECT 1 FROM pg_catalog.pg_tables WHERE schemaname=current_schema() AND tablename='trade_action_runs'").fetchone():
            return 0
        rows = conn.execute("SELECT r.* FROM trade_action_runs r WHERE r.config_id=%s AND r.status IN ('running','unknown','pending')" + filter_sql + ' LIMIT 128', filters).fetchall()
        for row in rows:
            if row['operation_id'] in v3_ids:
                continue
            if _reconciled_receipt(conn, row) is not None:
                count += 1
        conn.commit()
    return count


def initialize_trade_operations_schema(cursor):
    """Schema is installed by the explicit PostgreSQL migration command."""
    return None


def tool_result_status(result) -> str:
    if isinstance(result, str):
        try:
            # Compatibility with legacy tool responses containing JSON plus an explanation.
            parsed, _ = json.JSONDecoder().raw_decode(result.lstrip())
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, (dict, list)):
            return tool_result_status(parsed)
        lower = result.lower()
        if any(s in lower for s in ("❌", "error:", "failed", "失败", "insufficient", "blocked", "rejected")):
            return "unknown" if any(s in lower for s in ("timeout", "timed out", "network", "未知", "pending", "待核验", "未确认")) else "failed"
        if any(s in lower for s in ("pending", "unknown", "待核验", "未知", "未确认", "待核对")):
            return "unknown"
        if any(s in result for s in ("[Skip]", "[跳过]", "[Duplicate]")):
            return "skipped"
        if any(s in result for s in ("委托已提交", "下单成功", "Executed Strategy")):
            return "submitted"
        return "completed"
    if isinstance(result, list):
        statuses = [tool_result_status(item) for item in result]
        return next((status for status in ('unknown', 'pending', 'failed', 'submitted') if status in statuses),
                    'skipped' if statuses and all(status == 'skipped' for status in statuses) else 'completed')
    if isinstance(result, dict):
        status = str(result.get("status") or "").lower()
        if result.get('submitted') is False and result.get('error_code') in {
                'paper_account_restricted', 'paper_account_bankrupt', 'paper_reset_not_allowed', 'paper_epoch_changed'}:
            return 'failed'
        if (result.get('receipt_version') == 1 or result.get('contract_version') == 2) and status in {
                'failed', 'pending', 'unknown', 'submitted', 'completed', 'skipped', 'not_executed'}:
            return status
        if status == 'not_executed':
            return 'skipped'
        if status == 'partial':
            return 'failed'
        amendment_detail = result.get('amendment') or {}
        amendment = str(result.get('amendment_state') or (amendment_detail.get('state') if isinstance(amendment_detail, dict) else '') or '').lower()
        nested = result.get('results')
        if isinstance(nested, list) and nested:
            nested_status = tool_result_status(nested)
            if nested_status in {'unknown', 'failed'}:
                return nested_status
        else:
            nested_status = None
        if amendment == 'pending' or result.get('pending') is True:
            return 'unknown'
        if amendment in {'rejected', 'failed'}:
            return 'failed'
        if status in {"failed", "error", "rejected"}:
            return "failed"
        if status in {"unknown", "pending", "submitting", "running", "amending", "canceling"}:
            return "unknown"
        if status in {"completed", "filled", "closed", "cancelled", "canceled", "expired", "skipped", "confirmed", "unchanged"}:
            if nested_status == 'submitted':
                return 'submitted'
            return "completed" if status != "skipped" else "skipped"
        if result.get("error"):
            return "unknown"
        if amendment in {'confirmed', 'unchanged'}:
            return 'completed'
        if nested_status:
            return nested_status
        if result.get('success') is False:
            return 'failed'
        return "submitted"
    return "unknown"


def run_once(config_id: str, symbol: str, operation_id: str | None, request: dict, callback):
    from backend.utils.deployment_mode import ensure_execution_enabled
    ensure_execution_enabled()
    from backend import database
    operation_id = operation_id or uuid.uuid4().hex
    encoded = json.dumps(request, sort_keys=True, ensure_ascii=False, default=str)
    fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
    with database.get_db_conn() as conn:
        lock_scope(conn, 'trade-operation', config_id, operation_id)
        initialize_trade_operations_schema(conn.cursor())
        row = conn.execute("SELECT * FROM trade_action_runs WHERE config_id=%s AND operation_id=%s", (config_id, operation_id)).fetchone()
        if row:
            if row["request_hash"] != fingerprint or row["symbol"] != symbol:
                raise ValueError("操作 ID 已用于不同请求；禁止重用")
            existing = dict(row)
            scoped = has_scoped_evidence(conn, config_id, operation_id)
            if row['status'] in {'running', 'unknown', 'pending'} and not scoped and request.get('contract_version') != 3:
                refreshed = _reconciled_receipt(conn, row)
                if refreshed is not None:
                    conn.commit()
                    return refreshed
        else:
            existing = None
            now = time.time()
            conn.execute('INSERT INTO trade_action_runs(config_id,operation_id,symbol,request_hash,status,result,created_at,updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)', (config_id, operation_id, symbol, fingerprint, "running", None, now, now))
            conn.execute('INSERT INTO trade_operation_requests(config_id,operation_id,request_json) VALUES(%s,%s,%s)', (config_id, operation_id, encoded))
        conn.commit()
    if existing is not None:
        if scoped and is_independent_real(config_id) and request.get('contract_version') != 3:
            # All network reads are outside the reservation transaction. A replay
            # can refresh evidence but must never reach the financial callback.
            return refresh_operation_receipt(config_id, symbol, operation_id, existing['result'], read_exchange=False)
        return json.loads(existing['result']) if existing['result'] else {
            'status': 'unknown', 'operation_id': operation_id,
            'error': '上次操作未确认，需核验实际订单；不会重复提交'}
    token = current_operation_id.set(operation_id)
    ack_token = financial_ack_only.set(True)
    from backend.utils.trade_receipts import TradeAttempt, current_attempt, project_receipt
    attempt = TradeAttempt(operation_id, request.get('action', request.get('tool', 'operation')),
                           phase='untracked', submission_state='unknown')
    attempt_token = current_attempt.set(attempt)
    from backend.utils.execution_timing import stage
    try:
        with stage('financial_callback'):
            result = callback()
    except Exception as exc:
        if attempt.phase != 'untracked':
            result = project_receipt(attempt.plan, attempt.record, operation_id=operation_id,
                                     action=attempt.action, phase=attempt.phase,
                                     submission_state=attempt.submission_state, error=str(exc))
            if attempt.action == 'protect' and attempt.plan:
                result['accepted_order_ids'] = ['algo:' + str(leg['id']) for leg in attempt.plan.get('legs', [])
                                                if leg.get('operation_id') == operation_id and leg.get('id')
                                                and leg.get('submission_state') == 'submitted']
        else:
            # Uninstrumented compatibility callbacks cannot prove non-submission.
            result = {"status": "unknown", "operation_id": operation_id, "error": str(exc)}
    finally:
        current_attempt.reset(attempt_token)
        financial_ack_only.reset(ack_token)
        current_operation_id.reset(token)
    status = tool_result_status(result)
    try:
        with stage('ack_persist'), database.get_db_conn() as conn:
            lock_scope(conn, 'trade-operation', config_id, operation_id)
            from backend.utils.trade_evidence import append_receipt
            append_receipt(conn, config_id, operation_id, result)
            conn.execute("UPDATE trade_action_runs SET status=%s,result=%s,updated_at=%s WHERE config_id=%s AND operation_id=%s", (status, json.dumps(result, ensure_ascii=False, default=str), time.time(), config_id, operation_id))
            conn.commit()
    except Exception:
        import logging
        logging.getLogger(__name__).exception('Unable to persist receipt for %s/%s', config_id, operation_id)
        # The reserved intent still prevents a replay. Preserve the callback's
        # known exchange result even if local receipt persistence failed.
        decoded = _decode_receipt(result)
        if isinstance(decoded, dict):
            result = {**decoded, 'persistence_pending': True}
    return result


def is_independent_real(config_id: str) -> bool:
    from backend.config import config
    from backend.utils.exit_policy import effective_exit_mode
    cfg = config.get_config_by_id(config_id) or {}
    return cfg.get('mode') == 'REAL' and effective_exit_mode(cfg) == 'independent_exits'


def has_scoped_evidence(conn, config_id: str, operation_id: str) -> bool:
    return any(_operation_matches(row[0], operation_id) for row in conn.execute(
        'SELECT DISTINCT operation_id FROM trade_operation_evidence WHERE config_id=%s', (config_id,)))


def refresh_operation_receipt(config_id: str, symbol: str, operation_id: str, previous=None, *, read_exchange=True):
    from backend.utils.trade_recovery import recover_operation
    try:
        result = recover_operation(config_id, symbol, operation_id, read_exchange=read_exchange)
        if read_exchange and isinstance(result, dict):
            result.setdefault('query', {'status': 'failed' if result.get('error_code') in {
                'operation_not_found', 'account_scope_mismatch'} else 'completed',
                'queried_at': time.time(), 'observed_at': result.get('verified_at'), 'source': 'local_lookup',
                'errors': [result['error']] if result.get('error') else []})
            result.setdefault('continuation', {'assessment_state': 'needs_refresh', 'blocked_actions': [],
                                               'rules': [], 'advisory': True, 'requires_action_assessment': True})
        return result
    except Exception as exc:
        if previous is None:
            from backend.database import get_db_conn
            with get_db_conn() as conn:
                saved = conn.execute('SELECT symbol,result FROM trade_action_runs WHERE config_id=%s AND operation_id=%s',
                                     (config_id, operation_id)).fetchone()
            if saved and _same_symbol(saved['symbol'], symbol):
                previous = saved['result']
        receipt = _decode_receipt(previous)
        if isinstance(receipt, dict):
            receipt = dict(receipt)
            receipt['recovery'] = {**receipt.get('recovery', {}), 'last_error': str(exc)}
            receipt['position'] = {**receipt.get('position', {}), 'status': 'stale'}
            if receipt.get('current_position'):
                receipt['current_position'] = {**receipt['current_position'], 'status': 'stale'}
            receipt['query'] = {'status': 'failed', 'errors': [str(exc)], 'queried_at': time.time(),
                                'observed_at': receipt.get('verified_at'),
                                'source': 'exchange_read' if read_exchange else 'local_projection'}
            old_advice = receipt.get('continuation', {})
            receipt['continuation'] = {
                'assessment_state': 'needs_refresh', 'advisory': True, 'requires_action_assessment': True,
                'scope': old_advice.get('scope'), 'blocked_actions': [], 'rules': [],
                'previous_assessment': old_advice.get('previous_assessment', old_advice),
                'next_step': 'Call the intended trading tool directly; it checks current dependencies. '
                             'A query failure is not a trading denial. Do not resubmit an unknown original write.',
            }
            return receipt
        return {'status': 'unknown', 'operation_id': operation_id, 'error': str(exc),
                'query': {'status': 'failed', 'errors': [str(exc)], 'queried_at': time.time(),
                          'observed_at': None, 'source': 'exchange_read' if read_exchange else 'local_projection'},
                      'recovery': {'state': 'background', 'target_operation_id': operation_id}}
