"""Explicit, restartable classification of historical Paper ledgers."""

from decimal import Decimal
import json


class EvidenceConflict(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _balances(conn, account, key):
    """Verify one page. No ledger write until the final balance reconciles."""
    from . import paper, paper_storage

    epoch = account['account_epoch']
    reset = conn.execute(
        """SELECT id,payload::jsonb->>'account_epoch' FROM paper_events
                WHERE namespace=%s AND user_id=%s AND kind='reset' ORDER BY id DESC LIMIT 1""",
        key,
    ).fetchone()
    if (int(reset[1]) if reset else 0) != epoch:
        raise EvidenceConflict('reset_boundary')
    cursor, state = conn.execute(
        """SELECT cursor,progress FROM paper_account_work
                    WHERE namespace=%s AND user_id=%s AND kind='upgrade'""",
        key,
    ).fetchone()
    cursor = max(cursor, reset[0] if reset else 0)
    due = Decimal(state.get('due', '0'))
    paid = Decimal(state.get('paid', '0'))
    previous = paper.signed_cash(state['cash']) if state.get('cash') is not None else None
    last_period = state.get('last_period', 0)
    count = state.get('count', 0)
    evidence = state.get('evidence', [])
    reconstruct = 'initial_capital' not in account
    if reconstruct:
        if 'capital' not in state:
            row = conn.execute(
                """SELECT operation_id FROM paper_operations
                WHERE namespace=%s AND user_id=%s ORDER BY storage_id LIMIT 1""",
                key,
            ).fetchone()
            receipt = (
                paper_storage.one(
                    conn,
                    'paper_operations',
                    'result',
                    'namespace=%s AND user_id=%s AND operation_id=%s',
                    (*key, row[0]),
                )
                if row
                else None
            )
            initial = (receipt or {}).get('account', {}).get('cash')
            state.update(initial=initial, capital=initial, old_cash=initial, old_debt=0)
        account['initial_capital'] = state['initial']
    events, page = paper_storage.payload_page(
        conn,
        'paper_events',
        'namespace=%s AND user_id=%s',
        key,
        cursor=cursor,
        count=min(200, paper_storage.history_limit()),
    )
    if page['skipped_records']:
        raise EvidenceConflict('missing_evidence')
    for event in events:
        data = event['payload']
        if data.get('account_epoch', 0) != epoch:
            raise EvidenceConflict('epoch_conflict')
        if reconstruct and state['capital'] is not None:
            if event['kind'] == 'admin_adjustment':
                capital = Decimal(str(state['capital']))
                capital += paper.signed_cash(data.get('cash', state['old_cash'])) - paper.signed_cash(
                    state['old_cash']
                )
                capital -= paper.number(data.get('debt', state['old_debt'])) - paper.number(state['old_debt'])
                state['capital'] = paper.money(capital)
            recorded = {}
            if event['operation_id'] and 'cash_after' not in data:
                receipt = paper_storage.one(
                    conn,
                    'paper_operations',
                    'result',
                    'namespace=%s AND user_id=%s AND operation_id=%s',
                    (*key, event['operation_id']),
                )
                recorded = (receipt or {}).get('account', {})
            for field in ('cash', 'debt'):
                state['old_' + field] = recorded.get(
                    field, data.get(field + '_after', data.get(field, state['old_' + field]))
                )
        if 'cash_after' not in data:
            if paid or event['kind'] == 'interest':
                raise EvidenceConflict('missing_cash_evidence')
            previous = None
            continue
        cash = paper.signed_cash(data['cash_after'])
        if event['kind'] == 'interest':
            charge = paper.number(data['interest'], positive=True)
            period = data['period_end']
            settlement = conn.execute(
                """SELECT amount FROM paper_interest_settlements
                WHERE namespace=%s AND user_id=%s AND account_epoch=%s AND period_end=%s""",
                (*key, epoch, period),
            ).fetchone()
            if (
                period <= last_period
                or not settlement
                or Decimal(str(settlement[0])) != charge
                or previous is not None
                and previous != cash + charge
                or 'cash_before' in data
                and paper.signed_cash(data['cash_before']) != cash + charge
            ):
                raise EvidenceConflict('interest_evidence_conflict')
            last_period = period
            count += 1
            paid += charge
            due += max(charge - max(cash + charge, 0), 0)
            evidence.append(event['id'])
        elif due and previous is not None and cash > previous:
            due = max(due - (cash - previous), Decimal(0))
            evidence.append(event['id'])
        previous = cash
    if page['has_more']:
        state.update(
            due=str(due),
            paid=str(paid),
            cash=str(previous) if previous is not None else None,
            count=count,
            last_period=last_period,
            evidence=evidence,
        )
        conn.execute(
            """UPDATE paper_account_work SET cursor=%s,progress=%s WHERE
            namespace=%s AND user_id=%s AND kind='upgrade'""",
            (page['next_cursor'], json.dumps(state), *key),
        )
        return None
    if reconstruct:
        account['competition_capital'] = state['capital']
    actual = conn.execute(
        """SELECT count(*) FROM paper_interest_settlements WHERE
            namespace=%s AND user_id=%s AND account_epoch=%s AND amount>0""",
        (*key, epoch),
    ).fetchone()[0]
    if (
        count != actual
        or paid != paper.number(account['interest_paid'])
        or paid
        and previous != paper.signed_cash(account['cash'])
    ):
        raise EvidenceConflict('unverified_balance')
    if (
        account['account_status'] == 'bankrupt'
        and not paid
        and not account.get('bankruptcy_reason')
        and account['cash'] > account['debt']
        and not (account['positions'] or account['spot'])
    ):
        raise EvidenceConflict('missing_bankruptcy_evidence')
    if account.get('bankruptcy_reason') == 'insufficient_cash_for_interest' and not paid:
        raise EvidenceConflict('missing_interest')
    account['interest_due'] = paper.money(due)
    return evidence


def upgrade(conn, namespace, user_id):
    from . import paper, paper_work, paper_lifecycle as life, paper_policy, paper_statistics
    from .paper_storage import one

    key = namespace, user_id
    account = one(conn, 'paper_accounts', 'payload', 'namespace=%s AND user_id=%s', key)
    if account is None:
        return True
    legacy = account.get('lifecycle_version') != 2
    if legacy:
        reconstruct = 'initial_capital' not in account
        account["lifecycle_version"] = 2
    paper.upgrade_account(conn, account)
    if not paper_work.origins(conn, account):
        return False
    if legacy:
        if paper_policy._performance_scan(conn, account)[1] == 'paper_performance_scan_incomplete':
            return False
        conn.execute(
            "DELETE FROM paper_account_work WHERE namespace=%s AND user_id=%s AND kind='performance'", key
        )
        if reconstruct:
            account.pop('initial_capital', None)
        evidence = _balances(conn, account, key)
        if evidence is None:
            return False
        due = account['interest_due']
        if account['account_status'] == 'bankrupt' and (account['positions'] or account['spot']):
            if paper.snapshot(account, conn=conn)['net_equity'] is None:
                raise EvidenceConflict('unverified_recovery')
            if not due:
                account['account_status'] = 'active'
                paper._event(
                    conn,
                    account,
                    'bankruptcy_recovered',
                    dict(
                        previous_status='bankrupt',
                        account_status='active',
                        reason='active_positions_decoupled',
                        interest_due=0,
                        evidence_event_ids=evidence,
                    ),
                )
            else:
                account['account_status'] = 'restricted'
                paper._event(
                    conn,
                    account,
                    'interest_restricted',
                    dict(
                        previous_status='bankrupt',
                        account_status='restricted',
                        reason='interest_due',
                        interest_due=due,
                        evidence_event_ids=evidence,
                    ),
                )
        life.refresh_status(conn, account, evidence_event_ids=evidence)
        paper._save(conn, account)
    else:
        paper_work.sync(conn, account)
    paper_statistics.rebuild_account(conn, account)
    conn.execute(
        '''INSERT INTO paper_account_work(namespace,user_id,kind)
        SELECT namespace,user_id,'statistics' FROM paper_statistics_accounts WHERE namespace=%s AND user_id=%s AND NOT complete
        ON CONFLICT DO NOTHING''',
        key,
    )
    return True


def drain():
    from . import paper_work, store

    kinds = ('upgrade', 'origin', 'instruments', 'performance', 'statistics')
    while sum(paper_work.process(kind) for kind in kinds):
        pass
    with store.connection() as conn:
        return conn.execute("SELECT count(*) FROM paper_account_work WHERE kind!='finance'").fetchone()[0]


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument('--drain', required=True, action='store_true')
    parser.parse_args()
    from backend.storage import close_pool

    try:
        remaining = drain()
    finally:
        close_pool()
    print(f'Pending paper upgrades: {remaining}')
    raise SystemExit(int(bool(remaining)))
