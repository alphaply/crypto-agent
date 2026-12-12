"""Offline Paper maintenance benchmark, one disposable PostgreSQL database per run.

Run from the desired checkout with PYTHONPATH=. TEST_POSTGRES_URL=... (CREATEDB).
Use --active to open one identical contract per synthetic account. No credentials
or exchange access are needed. Only the random database created here is dropped.
"""

import argparse
import asyncio
from collections import Counter
import json
import os
from urllib.parse import urlsplit
import tempfile
import time
from unittest.mock import patch
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict


async def measure(active, count, duration, interval):
    from backend.mcp import paper, store
    from backend.storage.migrate import migrate

    migrate()
    store.put('settings', 'global', {'enabled': True, 'public_url': 'http://localhost:7860'})
    caller = dict(id='offline', key_type='paper', paper_namespace='benchmark', scopes=['read', 'trade'])
    counts = Counter()

    def quote(symbol, market_type='swap', *args, **kwargs):
        counts['quotes'] += 1
        return dict(
            symbol=symbol,
            market_type=market_type,
            exchange='binance',
            price=100,
            bid=100,
            ask=100,
            observed_at=time.time(),
        )

    paper.market = quote
    for i in range(count):
        user = str(i)
        paper.create_account(caller, user, 'bench-create-' + user)
        if active:
            paper.trade(caller, user, 'swap', 'BTC', 'open_long', 1, 'bench-open-' + user, leverage=10)
    counts.clear()
    execute = psycopg.Connection.execute

    def counted(self, statement, *args, **kwargs):
        counts['execute_calls'] += 1
        if str(statement).startswith(('UPDATE paper_accounts ', 'INSERT INTO paper_accounts')):
            counts['account_writes'] += 1
        return execute(self, statement, *args, **kwargs)

    stop = asyncio.Event()
    peak = 0
    with (
        patch.object(psycopg.Connection, 'execute', counted),
        patch.object(paper, 'maintenance_plan', wraps=paper.maintenance_plan) as plan,
    ):
        start = time.monotonic()
        cpu = time.process_time()
        while time.monotonic() - start < duration - 0.01:
            tick = time.monotonic()
            result = await paper.maintenance_round(stop)
            counts['processed'] += result['processed_instruments']
            counts['rounds'] += 1
            peak = max(peak, time.monotonic() - tick)
            await asyncio.sleep(max(0, min(duration, counts['rounds'] * interval) - (time.monotonic() - start)))
        counts.update(
            cpu_seconds=round(time.process_time() - cpu, 4),
            seconds=round(time.monotonic() - start, 3),
            plans=plan.call_count,
            peak_round_seconds=round(peak, 4),
        )
    print(json.dumps(dict(active=active, accounts=count, **counts)), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--active', action='store_true')
    parser.add_argument('--accounts', type=int, default=10)
    parser.add_argument('--seconds', type=int, default=600)
    parser.add_argument('--interval', type=float, default=15)
    args = parser.parse_args()
    dsn = os.environ['TEST_POSTGRES_URL']
    if (
        'test' not in conninfo_to_dict(dsn).get('dbname', '').lower()
        or min(args.accounts, args.seconds, args.interval) <= 0
    ):
        parser.error('Use a test database and positive arguments')
    name = 'crypto_test_bench_' + uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as tmp, psycopg.connect(dsn, autocommit=True) as admin:
        os.environ.update(
            DATABASE_URL=urlsplit(dsn)._replace(path='/' + name).geturl(),
            DATA_DIR=tmp,
            PYTHON_DOTENV_DISABLED='1',
            CONFIG_MASTER_KEY='synthetic-only',
        )
        from backend.storage import close_pool

        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        try:
            asyncio.run(measure(args.active, args.accounts, args.seconds, args.interval))
        finally:
            close_pool()
            admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))


if __name__ == '__main__':
    main()
