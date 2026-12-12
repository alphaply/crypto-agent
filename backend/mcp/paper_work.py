"""Durable work tied to the same transaction as the paper ledger."""

from datetime import datetime, timedelta
from decimal import Decimal
import json
import logging
import time

from backend.storage import try_lock_scope
from . import paper, paper_lifecycle as life, paper_policy as policy, paper_storage, store

logger = logging.getLogger(__name__)


def sync(conn, account):
    from .paper_orders import rows

    key = account['namespace'], account['user_id']
    targets = {
        ('spot' if kind == 'spot' else 'swap', item.get('symbol', name))
        for kind in ('spot', 'positions')
        for name, item in account[kind].items()
        if policy.visible(item, account=account, kind=kind, key=name)
    }
    targets.update(
        (item['market_type'], item['symbol'])
        for item in rows(conn, *key)
        if policy.visible(item, account=account, conn=conn)
    )
    untrusted = any(
        policy.classify(item)['classification'] == 'unresolved_origin'
        for kind in ('spot', 'positions')
        for item in account[kind].values()
    )
    if untrusted:
        conn.execute(
            "INSERT INTO paper_account_work(namespace,user_id,kind) VALUES(%s,%s,'origin') ON CONFLICT DO NOTHING",
            key,
        )
    old = {
        (row[0], row[1])
        for row in conn.execute(
            'SELECT market_type,symbol FROM paper_active_instruments WHERE namespace=%s AND user_id=%s', key
        )
    }
    for target in sorted(old - targets):
        conn.execute(
            'DELETE FROM paper_active_instruments WHERE namespace=%s AND user_id=%s AND market_type=%s AND symbol=%s',
            (*key, *target),
        )
    for target in sorted(targets - old):
        conn.execute(
            'INSERT INTO paper_active_instruments(namespace,user_id,market_type,symbol) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING',
            (*key, *target),
        )
    if account['debt'] or Decimal(account['interest_accrued']):
        midnight = datetime.fromtimestamp(account['interest_cursor'], life.BEIJING).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        due = (midnight + timedelta(days=1)).timestamp()
        conn.execute(
            """INSERT INTO paper_account_work(namespace,user_id,kind,due_at) VALUES(%s,%s,'finance',%s)
                     ON CONFLICT(namespace,user_id,kind) DO UPDATE SET due_at=excluded.due_at,
                     revision=paper_account_work.revision+1 WHERE paper_account_work.due_at IS DISTINCT FROM excluded.due_at""",
            (*key, due),
        )
    else:
        conn.execute("DELETE FROM paper_account_work WHERE namespace=%s AND user_id=%s AND kind='finance'", key)
    conn.execute(
        """DELETE FROM paper_account_work WHERE namespace=%s AND user_id=%s
          AND (kind IN ('upgrade','instruments') OR kind='origin' AND NOT %s AND NOT EXISTS (
          SELECT 1 FROM paper_origin_scans WHERE namespace=%s AND user_id=%s)
          OR kind='statistics' AND EXISTS (SELECT 1 FROM paper_statistics_accounts s WHERE s.namespace=%s AND s.user_id=%s
          AND complete AND cursor=coalesce((SELECT max(id) FROM paper_events WHERE namespace=s.namespace AND user_id=s.user_id),0)))""",
        (*key, untrusted, *key, *key),
    )


def origins(conn, account):
    from .paper_orders import rows

    account['_scan_origins'] = True
    account['_venue_origins'] = {}
    items = [(kind, name, item) for kind in ('spot', 'positions') for name, item in account[kind].items()]
    items.extend(('orders', o['order_id'], o) for o in rows(conn, account['namespace'], account['user_id']))
    pending = False
    for kind, name, item in items:
        if policy.classify(item)['classification'] != 'unresolved_origin':
            continue
        fact = policy.classify(item, account=account, conn=conn, kind=kind, key=name)
        policy.persist_origin(conn, account, kind, name, item, fact)
        account['_venue_origins'][kind + ':' + name] = fact
        pending |= not conn.execute(
            "SELECT (payload::jsonb->>'complete')::boolean FROM paper_origin_scans WHERE namespace=%s AND user_id=%s AND kind=%s AND resource_key=%s",
            (account['namespace'], account['user_id'], kind, name),
        ).fetchone()[0]
    account.pop('_scan_origins')
    return not pending


def _run(conn, key, kind):
    from . import paper_statistics as stats, paper_upgrade

    if not conn.execute('SELECT 1 FROM paper_accounts WHERE namespace=%s AND user_id=%s', key).fetchone():
        return True
    if kind == 'upgrade':
        return paper_upgrade.upgrade(conn, *key)
    account = paper._get(conn, *key)
    if account.get('_legacy'):
        raise ValueError('Pending lifecycle upgrade')
    if kind in ('statistics', 'performance'):
        where = ' WHERE namespace=%s AND user_id=%s AND kind=%s'
        rebuild = conn.execute(
            "SELECT progress ? 'rebuild' FROM paper_account_work" + where, (*key, kind)
        ).fetchone()[0]
        if rebuild:
            if kind == 'statistics':
                for table in ('paper_statistics_events', 'paper_statistics_cycles', 'paper_statistics_accounts'):
                    conn.execute(f'DELETE FROM {table} WHERE namespace=%s AND user_id=%s', key)
            else:
                conn.execute('DELETE FROM paper_performance_events WHERE namespace=%s AND user_id=%s', key)
                worker = policy.performance_worker(account)
                conn.execute(
                    'DELETE FROM paper_scan_progress WHERE worker IN (%s,%s)', (worker, worker + ':unresolved')
                )
            conn.execute("UPDATE paper_account_work SET progress='{}'" + where, (*key, kind))
    if kind == 'finance':
        life.settle(conn, account)
        life.refresh_status(conn, account)
        paper._save(conn, account)
    elif kind == 'statistics':
        stats.rebuild_account(conn, account)
        return conn.execute(
            'SELECT complete FROM paper_statistics_accounts WHERE namespace=%s AND user_id=%s', key
        ).fetchone()[0]
    elif kind == 'performance':
        return policy._performance_scan(conn, account)[1] != 'paper_performance_scan_incomplete'
    else:
        if kind == 'origin' and not origins(conn, account):
            return False
        sync(conn, account)
    return True


def process(kind, *, limit=None, seconds=None):
    started = time.monotonic()
    with store.connection() as conn:
        jobs = conn.execute(
            """SELECT namespace,user_id,revision FROM paper_account_work
            WHERE kind=%s AND due_at<=%s AND (kind='upgrade' OR NOT EXISTS (
                SELECT 1 FROM paper_account_work AS u WHERE u.namespace=paper_account_work.namespace
                  AND u.user_id=paper_account_work.user_id AND u.kind='upgrade')) ORDER BY due_at,namespace,user_id LIMIT %s""",
            (kind, time.time(), limit or paper_storage.batch_size()),
        ).fetchall()
    done = 0
    for ns, uid, rev in jobs:
        if seconds and time.monotonic() - started >= seconds:
            break
        key = ns, uid
        params = (*key, kind, rev)
        where = ' WHERE namespace=%s AND user_id=%s AND kind=%s AND revision=%s'
        try:
            with store.connection() as conn, paper_storage.transient_payloads():
                if not try_lock_scope(conn, 'paper-account', *key):
                    continue
                if not conn.execute('SELECT 1 FROM paper_account_work' + where + ' FOR UPDATE', params).fetchone():
                    continue
                if _run(conn, key, kind):
                    conn.execute('DELETE FROM paper_account_work' + where, params)
                conn.commit()
                done += 1
        except Exception as exc:
            logger.warning('paper_work kind=%s failure=%s', kind, type(exc).__name__)
            with store.connection() as conn:
                conn.execute(
                    'UPDATE paper_account_work SET due_at=%s,progress=progress || %s::jsonb' + where,
                    (
                        time.time() + 60,
                        json.dumps(dict(reason=getattr(exc, 'reason', type(exc).__name__))),
                        *params,
                    ),
                )
                conn.commit()
    return done
