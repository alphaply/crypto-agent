from unittest.mock import Mock

from backend.mcp import paper, paper_storage, paper_lifecycle, paper_statistics, store
from test_mcp_paper import create, ledger


def test_one_plan_one_quote_per_market_no_empty_writes(ledger, monkeypatch):
    caller, _, calls = ledger
    create(caller, 'idle')
    for user in ['first', 'second']:
        create(caller, user)
        paper.trade(caller, user, 'spot', 'BTC', 'buy', 1, 'open-spot')
        paper.trade(caller, user, 'swap', 'BTC', 'open_long', 1, 'open-swap')
    ticker = ledger[1]
    ticker['price'] = 101
    calls.clear()
    plan = Mock(wraps=paper.maintenance_plan)
    save = Mock(wraps=paper._save)
    monkeypatch.setattr(paper, 'maintenance_plan', plan)
    monkeypatch.setattr(paper, '_save', save)
    result = paper.reconcile()
    assert result == dict(processed_instruments=4, scanned_accounts=2)
    plan.assert_called_once()
    assert len(calls) == 2 and {kind for _, kind in calls} == {'spot', 'swap'}
    assert save.call_count == 2
    save.reset_mock()
    paper.reconcile()
    save.assert_not_called()
    paper_lifecycle.maintenance_finances()
    paper.get_account(caller, 'idle')
    paper.admin_accounts()
    assert paper_statistics.maintain_statistics() == 0
    save.assert_not_called()


def test_receipt_index_never_rewinds(ledger):
    caller, _, _ = ledger
    create(caller)
    for _ in range(2):
        paper_storage.recover_receipts()
        with store.connection() as conn:
            assert (
                conn.execute("SELECT cursor FROM paper_scan_progress WHERE worker='receipt-index'").fetchone()[0]
                == 1
            )


def test_large_page_is_planned_once_and_stopped_tail_does_not_advance(monkeypatch):
    from threading import Event
    from backend.mcp import paper_orders

    items = [
        dict(namespace='n', user_id=str(i), market_type='spot', symbol='BTC/USDT', storage_id=i + 1)
        for i in range(512)
    ]
    plan = Mock(return_value=dict(items=items, scanned_accounts=512, next_cursor=512))
    advance = Mock()
    quote = Mock(side_effect=lambda *args: dict(observed_at=paper.time.time()))
    mark = Mock()
    monkeypatch.setattr(paper, 'maintenance_plan', plan)
    monkeypatch.setattr(paper, '_advance', advance)
    monkeypatch.setattr(paper_orders, 'get_quote', quote)
    monkeypatch.setattr(paper, '_mark_user', mark)
    stop = Event()
    assert paper._page(stop)['processed_instruments'] == 512
    plan.assert_called_once_with(advance=False)
    quote.assert_called_once()
    advance.assert_called_once_with(512, [])
    advance.reset_mock()
    mark.side_effect = lambda *args: stop.set()
    assert paper._page(stop)['processed_instruments'] == 1
    advance.assert_not_called()
