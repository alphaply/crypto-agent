"""Replaying migration DDL and interrupted financial evidence on isolated PostgreSQL."""

import json
import shutil

import psycopg

from backend.mcp import paper, paper_upgrade, paper_work, store
from backend.storage.migrate import MIGRATIONS_DIR, migrate
from test_mcp_paper import create, ledger
from test_paper_interest_bankruptcy import _old_interest_failure, clock
from test_postgres_migrations import blank_database


def test_0020_to_0023_and_idempotent_ddl(blank_database, tmp_path):
    files = sorted(MIGRATIONS_DIR.glob('*.sql'))
    for file in files[:20]:
        shutil.copy(file, tmp_path)
    migrate(dsn=blank_database, directory=tmp_path)
    with psycopg.connect(blank_database) as conn:
        conn.execute("INSERT INTO paper_accounts(namespace,user_id,payload) VALUES('demo','123','{}')")
        old = conn.execute("SELECT checksum FROM schema_migrations ORDER BY version").fetchall()
    assert len(migrate(dsn=blank_database)['applied']) == 3
    assert not migrate(dsn=blank_database)['applied']
    with psycopg.connect(blank_database) as conn:
        for file in files[20:23]:
            conn.execute(file.read_text())
        assert (
            conn.execute("SELECT checksum FROM schema_migrations WHERE version<=20 ORDER BY version").fetchall()
            == old
        )
        assert conn.execute('SELECT kind FROM paper_account_work').fetchall() == [('upgrade',)]
        assert conn.execute('SELECT payload FROM paper_accounts').fetchone() == ('{}',)


def test_resume_legacy_upgrade_preserves_receipts_and_ledger(ledger, clock, monkeypatch):
    caller, _, _ = ledger
    create(caller)
    paper.bank(caller, '123456', 'borrow', 1000, 'migration-borrow')
    paper.trade(caller, '123456', 'spot', 'BTC', 'buy', 1, 'migration-buy')
    paper.admin_update('qqbot', '123456', paper.AccountUpdate(cash=3))
    clock[0] += 86400
    _old_interest_failure('123456', 10, clock[0])
    hashes = "SELECT operation_id,md5(result) FROM paper_operations ORDER BY operation_id"
    with store.connection() as conn:
        original = conn.execute(hashes).fetchall()
        conn.execute("UPDATE paper_accounts SET payload=(payload::jsonb-'lifecycle_version'-'interest_due')::text")
        conn.commit()
    monkeypatch.setenv('PAPER_HISTORY_SCAN_LIMIT', '1')
    for _ in range(12):
        paper_work.process('upgrade')
        with store.connection() as conn:
            pending = conn.execute("SELECT cursor FROM paper_account_work WHERE kind='upgrade'").fetchone()
            if pending and pending[0]:
                break
    assert pending and pending[0] > 0
    assert not paper.get_account(caller, '123456')['can_reset']
    assert paper_upgrade.drain() == paper_upgrade.drain() == 0
    with store.connection() as conn:
        assert list(map(tuple, conn.execute(hashes))) == list(map(tuple, original))
        assert (
            conn.execute("SELECT count(*) FROM paper_events WHERE kind='interest_restricted'").fetchone()[0] == 1
        )
        assert conn.execute("SELECT count(*) FROM paper_active_instruments").fetchone()[0] == 1
        raw = json.loads(conn.execute('SELECT payload FROM paper_accounts').fetchone()[0])
        assert (raw['lifecycle_version'], raw['cash'], raw['debt'], raw['interest_paid'], raw['interest_due']) == (
            2,
            -7,
            1000,
            10,
            7,
        )


def test_event_mutation_invalidates_only_affected_account(ledger):
    caller, _, _ = ledger
    for user in ['one', 'two']:
        create(caller, user)
    with store.connection() as conn:
        conn.execute("UPDATE paper_events SET timestamp=timestamp+1 WHERE user_id='one'")
        dirty = conn.execute("SELECT user_id,kind FROM paper_account_work").fetchall()
        assert set(map(tuple, dirty)) == {('one', 'statistics'), ('one', 'performance')}
        conn.commit()
    assert paper_upgrade.drain() == 0
    with store.connection() as conn:
        assert conn.execute(
            'SELECT bool_and(s.timestamp=e.timestamp) FROM paper_statistics_events s JOIN paper_events e ON s.event_id=e.id'
        ).fetchone()[0]
