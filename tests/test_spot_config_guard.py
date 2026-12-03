import sqlite3

import pytest

from backend import database
from backend.utils.spot_config_guard import assert_spot_config_change_allowed
from backend.utils.spot_execution import _initialize


@pytest.fixture
def spot_config(tmp_path, monkeypatch, financial_pg):
    path = tmp_path / 'guard.db'
    with sqlite3.connect(path) as conn:
        pass  # PostgreSQL migrations are installed by financial_pg.
        _initialize(conn)
    monkeypatch.setattr(database, 'DB_NAME', str(path))
    return {'config_id': 'spot', 'mode': 'SPOT_DCA', 'symbol': 'BTC/USDT',
            'symbols': ['BTC/USDT', 'ETH/USDT'], 'exchange_profile_id': 'a'}


def test_empty_task_can_change_symbols_and_account(spot_config):
    assert_spot_config_change_allowed(spot_config, {**spot_config, 'symbols': ['BTC/USDT'], 'exchange_profile_id': 'b'})


@pytest.mark.parametrize('status', ['OPEN', 'PARTIAL', 'FILLED', 'CANCELLED'])
def test_spot_config_edits_and_deletion_are_not_blocked_by_orders(spot_config, status):
    database.save_order_log('owned', 'ETH/USDT', 'spot', 'buy', 10, 0, 0, '',
                            trade_mode='SPOT_DCA', config_id='spot', amount=2, status=status)
    assert_spot_config_change_allowed(spot_config, {**spot_config, 'symbols': ['BTC/USDT']})
    assert_spot_config_change_allowed(spot_config, {**spot_config, 'exchange_profile_id': 'b'})
    assert_spot_config_change_allowed(spot_config, {'config_id': 'spot', 'mode': 'DELETED'})
    assert_spot_config_change_allowed(spot_config, {**spot_config, 'symbols': ['BTC/USDT', 'ETH/USDT', 'SOL/USDT']})


@pytest.fixture(autouse=True)
def _postgres_storage(financial_pg):
    """Run original financial contracts against an isolated PostgreSQL schema."""
    yield
