"""Account lifecycle and atomic finances. Callers hold the account write locks."""
from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import time
from functools import wraps

from backend.storage import lock_scope
from . import store

execution_epoch = ContextVar('paper_execution_epoch', default=None)
BEIJING = timezone(timedelta(hours=8))
UNIT = Decimal('.00000001')


def initialize(account: dict, conn=None) -> None:
    from . import paper
    account.setdefault('lifecycle_version', 2)
    account.setdefault('reserved_spot', {})
    account.setdefault('interest_due', 0)
    account.setdefault('restriction_reason', None)
    account.setdefault('account_epoch', 0)
    account.setdefault('reset_count', 0)
    account.setdefault('account_status', 'active')
    # An upgraded ledger has no pre-upgrade interest liability.
    account.setdefault('interest_cursor', time.time())
    account.setdefault('interest_accrued', '0')
    if 'interest_rate_at_cursor' not in account:
        account['interest_rate_at_cursor'] = str(paper.settings(conn)['daily_interest_rate'])
    account.setdefault('interest_paid', 0)


def interest_reserve(account: dict, conn=None) -> dict | None:
    """Project unpaid interest without settling, reserving cash or changing status."""
    from . import paper
    principal = paper.number(account['debt'])
    accrued = Decimal(account['interest_accrued'])
    if principal == 0 and accrued <= 0:
        return None
    if conn is None:
        with store.connection() as conn:
            return interest_reserve(account, conn)
    cursor = account['interest_cursor']
    now = max(time.time(), cursor)
    settlement = (datetime.fromtimestamp(now, BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
                  + timedelta(days=1)).timestamp()
    rate = Decimal(account['interest_rate_at_cursor'])
    latest = conn.execute('SELECT daily_rate FROM paper_bank_rates WHERE effective_at<=%s '
                          'ORDER BY effective_at DESC,revision DESC LIMIT 1', (cursor,)).fetchone()
    if latest:
        rate = Decimal(str(latest[0]))
    changes = conn.execute('SELECT effective_at,daily_rate FROM paper_bank_rates WHERE effective_at>%s '
                           'AND effective_at<=%s ORDER BY effective_at,revision', (cursor, now)).fetchall()
    overdue = Decimal(0)
    estimate = Decimal(0)
    # Writes settle before changing principal. Only rates can change since the
    # stored cursor. Follow the same daily rounding and carry as settle().
    for boundary, next_rate in [*[(r[0], Decimal(str(r[1]))) for r in changes], (settlement, None)]:
        while cursor < boundary:
            day_end = (datetime.fromtimestamp(cursor, BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
                       + timedelta(days=1)).timestamp()
            end = min(boundary, day_end)
            accrued += principal * rate * Decimal(str(end - cursor)) / Decimal(86400)
            cursor = end
            if cursor == day_end:
                charged = accrued.quantize(UNIT)
                if day_end <= now:
                    overdue += charged
                else:
                    estimate = charged
                accrued -= charged
        if next_rate is not None:
            rate = next_rate
    daily = principal * rate
    required = overdue + estimate
    if daily <= 0 and required <= 0:
        return None
    available = max(paper.signed_cash(account['cash']) - paper.number(account.get('reserved_cash', 0)), Decimal(0))
    shortfall = paper.money(max(required - available, Decimal(0)))

    def amount(value):
        return f'{paper.money(value):.8f}'.rstrip('0').rstrip('.')

    message = (f'请预留 USDT 支付借款利息：按当前本金和日利率，完整一天约 {amount(daily)} U，'
               f'下次北京时间零点预计扣息 {amount(estimate)} U；扣除挂单占用后可用现金 {amount(available)} U。')
    if overdue > 0:
        message += f'另有已到期未扣利息 {amount(overdue)} U，合计预计需预留 {amount(required)} U。'
    if shortfall > 0:
        message += f'预计还差 {amount(shortfall)} U，请留足现金或调整挂单。'
    message += '这是提醒，不冻结资金；借还款或调息会改变实际扣息金额。'
    return {'currency': 'USDT', 'daily_interest_rate': float(rate),
            'estimated_daily_interest': paper.money(daily), 'estimated_next_interest': paper.money(estimate),
            'overdue_interest': paper.money(overdue), 'estimated_required_cash': paper.money(required),
            'next_settlement_at': settlement, 'available_cash': paper.money(available), 'shortfall': shortfall,
            'advisory_only': True, 'message': message}


RULES = '北京时间每日零点按未还本金分段计单利。扣息看实际现金，挂单占用只影响可用余额。欠息已计入负现金，不计复利。仍有持仓或现货时可平仓、卖币、撤单、设置退出保护、合规减保证金或收款补足。空仓且净资产不大于零时破产，可收款、撤单、按可用余额还款。收款补清欠息且净资产转正后自动恢复。仅破产用户本人可通过 QQBot/MCP 明确发起下海重置。'
ACTIONS = {
    'active': (
        'open_long open_short buy close_long close_short sell place_entry edit_entry place_exit '
        'edit_exit cancel_order set_protection add_margin reduce_margin set_leverage borrow repay '
        'transfer_out receive_transfer'
    ).split(),
    'restricted': (
        'close_long close_short sell place_exit edit_exit cancel_order set_protection '
        'reduce_margin repay receive_transfer'
    ).split(),
    'bankrupt': 'cancel_order repay receive_transfer reset'.split(),
}
RECOVERY = {
    'active': [],
    'restricted': 'close_long close_short sell reduce_margin receive_transfer cancel_order repay'.split(),
    'bankrupt': 'receive_transfer cancel_order repay reset'.split(),
}
REASONS = {'active': None, 'restricted': 'interest_due', 'bankrupt': 'nonpositive_net_equity'}
FIELDS = (
    'account_status',
    'restriction_reason',
    'interest_due',
    'allowed_actions',
    'recovery_actions',
    'can_reset',
    'account_epoch',
)


def fields(view):
    return {key: view[key] for key in FIELDS if key in view}


def projection(account, *, known=True):
    status = account['account_status']
    reset = (
        status == 'bankrupt'
        and known
        and not account.get('_legacy')
        and account.get('account_type') != 'bot'
        and not account.get('user_id', '').startswith('bot:')
        and not account['positions']
        and not account['spot']
        and Decimal(str(account['cash'])) <= Decimal(str(account['debt']))
    )
    return dict(
        account_status=status,
        restriction_reason=REASONS[status],
        interest_due=account['interest_due'],
        account_epoch=account['account_epoch'],
        allowed_actions=[x for x in ACTIONS[status] if reset or x != 'reset'],
        recovery_actions=[x for x in RECOVERY[status] if reset or x != 'reset'],
        can_reset=reset,
    )


def apply_cash_flow(account, flow):
    from . import paper

    delta = Decimal(str(flow)).quantize(UNIT)
    account['cash'] = paper.money(paper.signed_cash(account['cash']) + delta)
    if delta > 0:
        account['interest_due'] = paper.money(max(Decimal(0), paper.number(account['interest_due']) - delta))


def refresh_status(conn, account, operation_id=None, **evidence):
    from . import paper

    previous = account['account_status']
    status = previous
    if not account['positions'] and not account['spot']:
        view = paper.snapshot(account, conn=conn)
        if view['net_equity'] is not None:
            status = 'bankrupt' if view['net_equity'] <= 0 else 'active'
    if status != 'bankrupt':
        if account['interest_due'] > 0:
            status = 'restricted'
        elif account['cash'] >= 0:
            status = 'active'
    account.update(account_status=status, restriction_reason=REASONS[status])
    if status == 'bankrupt':
        account['bankruptcy_reason'] = REASONS[status]
    else:
        account.pop('bankruptcy_reason', None)
    if previous == status:
        return
    event = (
        'bankruptcy'
        if status == 'bankrupt'
        else 'interest_restricted'
        if status == 'restricted'
        else 'bankruptcy_recovered'
        if previous == 'bankrupt'
        else 'interest_restriction_lifted'
    )
    paper._event(
        conn,
        account,
        event,
        dict(
            previous_status=previous,
            account_status=status,
            reason=REASONS[status] or event,
            interest_due=account['interest_due'],
            **evidence,
        ),
        operation_id,
    )


class StateError(ValueError):
    def __init__(self, code, message, view=None):
        super().__init__(message)
        self.data = dict(
            error_code=code,
            message=message,
            error=message,
            status='failed',
            submitted=False,
            submission='not_submitted',
            **(view or {}),
        )


def assert_epoch(account):
    expected = execution_epoch.get()
    if expected is not None and expected != account['account_epoch']:
        raise StateError('paper_epoch_changed', '账户周期已变化，请重新读取账户。')


def authorize_action(account, action, conn=None):
    from . import paper

    assert_epoch(account)
    state = projection(account)
    if state['can_reset'] and conn is not None:
        state = fields(paper.snapshot(account, conn=conn))
    if (
        action in state['allowed_actions']
        or action in ('preferences', 'leverage', 'configure')
        and account['account_status'] != 'bankrupt'
    ):
        return
    if action == 'reset':
        raise StateError('paper_reset_not_allowed', '仅符合破产条件的非机器人账户本人可明确发起下海重置。', state)
    due = f"{account['interest_due']:.8f}".rstrip('0').rstrip('.')
    if account['account_status'] == 'restricted':
        raise StateError('paper_account_restricted', f'尚欠 {due} USDT，可平仓、卖币或收款补足。', state)
    if account['account_status'] == 'bankrupt':
        raise StateError(
            'paper_account_bankrupt',
            f'账户已破产，未清欠息 {due} USDT。可收款、撤单或按可用余额还款。欠息清零且净资产转正后自动恢复。',
            state,
        )
    raise ValueError('Unsupported paper action')


def capture_epoch(function):
    """Bind pre-quote intent to its account cycle, including legacy single calls."""
    @wraps(function)
    def wrapped(caller, user_id, *args, **kwargs):
        if execution_epoch.get() is not None:
            return function(caller, user_id, *args, **kwargs)
        from . import paper
        namespace = paper.require(caller, 'trade')
        paper.require(caller, 'read')
        paper.identity(user_id)
        with store.connection() as conn:
            row = conn.execute("SELECT COALESCE((payload::jsonb->>'account_epoch')::bigint,0) "
                               'FROM paper_accounts WHERE namespace=%s AND user_id=%s', (namespace, user_id)).fetchone()
        if row is None:
            raise ValueError('Paper account does not exist')
        token = execution_epoch.set(row[0])
        try:
            return function(caller, user_id, *args, **kwargs)
        finally:
            execution_epoch.reset(token)
    return wrapped


def update_settings(payload) -> dict:
    from backend.utils.deployment_mode import ensure_execution_enabled
    ensure_execution_enabled()
    config = payload.model_dump()
    with store.connection() as conn:
        lock_scope(conn, 'paper-bank-policy')
        record_rate_change(conn, config)
        conn.execute("INSERT INTO mcp_records(kind,id,payload) VALUES('paper_settings','global',%s) "
                     'ON CONFLICT(kind,id) DO UPDATE SET payload=excluded.payload', (json.dumps(config),))
        conn.commit()
    return config


def record_rate_change(conn, config: dict) -> None:
    from . import paper
    lock_scope(conn, 'paper-bank-policy')
    old = paper.settings(conn)
    if config['daily_interest_rate'] != old['daily_interest_rate']:
        conn.execute('INSERT INTO paper_bank_rates(effective_at,daily_rate) VALUES(%s,%s)',
                     (time.time(), str(config['daily_interest_rate'])))


def settle(conn, account: dict, now: float | None = None) -> None:
    from . import paper
    if account.get('_legacy'):
        raise ValueError('Paper account upgrade pending')
    if not account['debt'] and not Decimal(account['interest_accrued']):
        return
    # A rate revision must commit before a settlement can move past its
    # effective timestamp, or a concurrent edit could be missed forever.
    lock_scope(conn, 'paper-bank-policy')
    initialize(account, conn)
    now = time.time() if now is None else now
    cursor = account['interest_cursor']
    if now <= cursor:
        return
    accrued = Decimal(account['interest_accrued'])
    rate = Decimal(account['interest_rate_at_cursor'])
    latest = conn.execute('SELECT daily_rate FROM paper_bank_rates WHERE effective_at<=%s '
                          'ORDER BY effective_at DESC,revision DESC LIMIT 1', (cursor,)).fetchone()
    if latest:
        rate = Decimal(str(latest[0]))
    rates = conn.execute('SELECT effective_at,daily_rate FROM paper_bank_rates WHERE effective_at>%s '
                         'AND effective_at<=%s ORDER BY effective_at,revision', (cursor, now)).fetchall()
    changes = [(r[0], Decimal(str(r[1]))) for r in rates]
    principal = paper.number(account['debt'])
    while cursor < now:
        day_end = (datetime.fromtimestamp(cursor, BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
                   + timedelta(days=1)).timestamp()
        boundary = min(now, day_end, changes[0][0] if changes else now)
        accrued += principal * rate * Decimal(str(boundary - cursor)) / Decimal(86400)
        cursor = boundary
        if cursor == day_end:
            charged = accrued.quantize(UNIT)
            inserted = conn.execute('INSERT INTO paper_interest_settlements(namespace,user_id,account_epoch,period_end,amount) '
                                    'VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING period_end',
                                    (account['namespace'], account['user_id'], account['account_epoch'], day_end, charged)).fetchone()
            if inserted and charged:
                cash = paper.signed_cash(account['cash'])
                prior = paper.number(account['interest_due'])
                account['interest_due'] = paper.money(prior + max(charged - max(cash, 0), 0))
                account['cash'] = paper.money(cash - charged)
                account['interest_paid'] = paper.money(Decimal(str(account['interest_paid'])) + charged)
                paper._event(conn, account, 'interest', dict(interest=paper.money(charged), period_end=day_end,
                             cash_before=paper.money(cash), interest_due_before=paper.money(prior)))
                refresh_status(conn, account, period_end=day_end)
            accrued -= charged
        while changes and changes[0][0] == cursor:
            _, rate = changes.pop(0)
    account.update(interest_cursor=now, interest_accrued=str(accrued), interest_rate_at_cursor=str(rate))


def _record(conn, caller, account, operation_id, fingerprint, result):
    from . import paper
    encoded = json.dumps(result, allow_nan=False)
    conn.execute('INSERT INTO paper_operations(namespace,user_id,operation_id,fingerprint,principal,result) VALUES(%s,%s,%s,%s,%s,%s)',
                 (account['namespace'], account['user_id'], operation_id, fingerprint, caller['id'], encoded))
    from .paper_storage import receipt_revision
    receipt_revision(conn, account['namespace'], account['user_id'], operation_id, encoded)
    paper._save(conn, account)


@capture_epoch
def transfer(caller, user_id, recipient_user_id, amount, operation_id):
    from . import paper
    from .paper_orders import refresh_reservations
    from backend.utils.deployment_mode import ensure_execution_enabled
    ensure_execution_enabled()
    namespace = paper.require(caller, 'trade')
    paper.require(caller, 'read')
    paper.identity(user_id)
    paper.identity(recipient_user_id)
    if user_id == recipient_user_id:
        raise ValueError('Transfer requires two different accounts')
    amount = paper.number(amount, positive=True)
    if amount != amount.quantize(UNIT):
        raise ValueError('Transfer amounts support up to 8 decimal places')
    request = {'action': 'transfer', 'recipient_user_id': recipient_user_id, 'amount': paper.money(amount)}
    with store.connection() as conn:
        for target in sorted((user_id, recipient_user_id)):
            lock_scope(conn, 'paper-account', namespace, target)
        fingerprint, previous = paper._receipt(conn, namespace, user_id, operation_id, request)
        if previous is not None:
            return previous
        sender = paper._get(conn, namespace, user_id)
        assert_epoch(sender)
        recipient = paper._get(conn, namespace, recipient_user_id)
        from copy import deepcopy
        originals = [deepcopy(sender),deepcopy(recipient)]
        for account in (sender, recipient):
            refresh_reservations(conn, account)
            settle(conn, account)
            refresh_status(conn, account)
        try:
            authorize_action(sender, 'transfer_out', conn)
            if not sender['enabled']:
                raise ValueError('Sender account is disabled')
            if amount > paper.signed_cash(sender['cash']) - paper.number(sender['reserved_cash']):
                raise ValueError('Transfer exceeds available cash')
        except ValueError:
            for before,account in zip(originals,(sender, recipient)):
                if before!=account:
                    paper._save(conn, account)
            conn.commit()
            raise
        apply_cash_flow(sender, -amount)
        apply_cash_flow(recipient, amount)
        for account, flow in ((sender, -amount), (recipient, amount)):
            if account.get('competition_capital') is not None:
                account['competition_capital'] = paper.money(Decimal(str(account['competition_capital'])) + flow)
        conn.execute('INSERT INTO paper_transfers(namespace,sender,operation_id,recipient,amount,sender_epoch,recipient_epoch) '
                     'VALUES(%s,%s,%s,%s,%s,%s,%s)',
                     (namespace, user_id, operation_id, recipient_user_id, amount, sender['account_epoch'], recipient['account_epoch']))
        details = {'amount': paper.money(amount), 'currency': 'USDT', 'sender_user_id': user_id, 'recipient_user_id': recipient_user_id}
        paper._event(conn, sender, 'transfer_out', details, operation_id)
        paper._event(conn, recipient, 'transfer_in', details, operation_id)
        refresh_status(conn, sender, operation_id)
        refresh_status(conn, recipient, operation_id)
        view = paper.snapshot(sender, conn=conn)
        result = {'status': 'completed', 'action': 'transfer', 'currency': 'USDT',
                  'operation_id': operation_id, **details, 'cash_after': view['cash'],
                  'available_cash': view['available_cash'], 'reserved_cash': view['reserved_cash'],
                  'account': view, **fields(view)}
        if view['interest_reserve'] is not None:
            result['interest_reserve'] = view['interest_reserve']
        _record(conn, caller, sender, operation_id, fingerprint, result)
        paper._save(conn, recipient)
        conn.commit()
    return result


@capture_epoch
def reset(caller, user_id, operation_id):
    from . import paper
    from .paper_orders import rows, finish
    def change(account, conn):
        if account['account_type'] == 'bot' or account['account_status'] != 'bankrupt':
            raise ValueError('Only a bankrupt user can request 下海')
        epoch, count = account['account_epoch'] + 1, account['reset_count'] + 1
        account.pop('bankruptcy_reason', None)
        for order in rows(conn, account['namespace'], account['user_id']):
            finish(conn, account, order, 'cancelled', 'Account reset: old cycle ended')
        cfg = paper.settings(conn)
        account.update(name=user_id, cash=paper.money(cfg['initial_balance']), debt=0, loan_limit=cfg['loan_limit'],
                       leverage=1, markets=['spot', 'swap'], enabled=True, spot={}, positions={},
                       realized_pnl=0, fees=0, reserved_cash=0, reserved_spot={},
                       initial_capital=cfg['initial_balance'], competition_capital=cfg['initial_balance'],
                       leaderboard_visible=True, notifications_enabled=True, account_status='active',
                       account_epoch=epoch, reset_count=count, interest_cursor=time.time(), interest_accrued='0',
                       interest_rate_at_cursor=str(cfg['daily_interest_rate']), interest_paid=0, interest_due=0, restriction_reason=None)
        return {'reset_count': count, 'account_epoch': epoch}
    return paper._write(caller, user_id, operation_id, {'action': 'reset'}, change)


def clear_accounts(*, namespace: str | None = None, clear_call_logs: bool = False, rebuild_bots: bool = True) -> dict:
    """Atomically clear paper accounts, orders, ledgers, and projections while retaining rules and API keys."""
    from backend.utils.deployment_mode import ensure_execution_enabled
    from . import paper, paper_competition
    ensure_execution_enabled()
    target_ns = paper.identity(namespace, 'namespace') if namespace else None
    tables = (
        'paper_accounts', 'paper_orders', 'paper_events', 'paper_operations',
        'paper_active_instruments', 'paper_account_work',
        'paper_batches', 'paper_batch_children', 'paper_batch_status',
        'paper_receipt_revisions', 'paper_receipt_watch', 'paper_raw_versions',
        'paper_source_revisions', 'paper_resource_origins', 'paper_origin_scans',
        'paper_performance_events', 'paper_ranking_projection',
        'paper_interest_settlements', 'paper_transfers',
        'paper_statistics_accounts', 'paper_statistics_events', 'paper_statistics_cycles',
    )
    existing_accounts = []
    with store.connection() as conn:
        lock_scope(conn, 'paper-finance-scan')
        lock_scope(conn, 'paper-statistics-maintenance')
        where_ns = 'WHERE namespace=%s' if target_ns else ''
        params_ns = (target_ns,) if target_ns else ()
        raw_rows = conn.execute(
            f'SELECT namespace, user_id, payload FROM paper_accounts {where_ns} ORDER BY namespace, user_id',
            params_ns,
        ).fetchall()
        existing_accounts = [
            {
                'namespace': row['namespace'],
                'user_id': row['user_id'],
                'account_type': (json.loads(row['payload']).get('account_type') if row['payload'] else None)
                or ('bot' if str(row['user_id']).startswith('bot:') else 'user'),
            }
            for row in raw_rows
        ]
        for ns in sorted({row['namespace'] for row in existing_accounts} | ({target_ns} if target_ns else set())):
            lock_scope(conn, 'paper-ranking', ns)
        for row in existing_accounts:
            lock_scope(conn, 'paper-account', row['namespace'], row['user_id'])
        existing_tables = {
            row[0]
            for row in conn.execute("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname=current_schema()")
        }
        for table in tables:
            if table in existing_tables:
                conn.execute(f'DELETE FROM {table} {where_ns}', params_ns)
        if 'paper_scan_progress' in existing_tables:
            if target_ns is None:
                conn.execute('DELETE FROM paper_scan_progress')
            else:
                import hashlib
                for account in existing_accounts:
                    digest = hashlib.sha256((target_ns + '\0' + account['user_id']).encode()).hexdigest()
                    conn.execute('DELETE FROM paper_scan_progress WHERE worker LIKE %s', ('performance:' + digest + '%',))
                conn.execute('DELETE FROM paper_scan_progress WHERE starts_with(worker,%s)', (f'ranking:{target_ns}:',))
                conn.execute(
                    "UPDATE paper_scan_progress SET cursor=0, payload='{}' "
                    "WHERE worker IN ('maintenance','finances','statistics:accounts','bootstrap')"
                )
        if clear_call_logs and 'paper_tool_calls' in existing_tables:
            conn.execute(f'DELETE FROM paper_tool_calls {where_ns}', params_ns)
        conn.commit()
    paper_competition.clear_leaderboard_cache()
    rebuilt = []
    if rebuild_bots:
        key_namespaces = {
            row.get('paper_namespace')
            for row in store.list_records('key')
            if row.get('key_type') == 'paper' and not row.get('revoked') and row.get('paper_namespace')
        }
        bot_namespaces = {row['namespace'] for row in existing_accounts if row.get('account_type') == 'bot'}
        candidates = (key_namespaces | bot_namespaces)
        if target_ns is not None:
            candidates = {target_ns} if target_ns in candidates else set()
        for ns in sorted(candidates):
            paper_competition.ensure_bot_namespace(ns)
            rebuilt.append(ns)
    result = {
        'cleared_accounts': len(existing_accounts),
        'namespace': target_ns,
        'cleared_call_logs': bool(clear_call_logs),
        'rebuilt_bot_namespaces': rebuilt,
    }
    store.audit_safely(
        'admin',
        'paper_clear_accounts',
        'completed',
        request={'namespace': target_ns, 'clear_call_logs': bool(clear_call_logs), 'rebuild_bots': bool(rebuild_bots)},
        result=result,
    )
    return result


def maintenance_finances():
    from . import paper, paper_work
    if paper.settings()['enabled']:
        paper_work.process('finance')


from .paper_storage import bounded
transfer = bounded(transfer)
maintenance_finances = bounded(maintenance_finances)
