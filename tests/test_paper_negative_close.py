import pytest

from backend.mcp import paper, paper_lifecycle as life
from test_mcp_paper import create, ledger


@pytest.mark.parametrize('side,direction', [('long', 1), ('short', -1)])
@pytest.mark.parametrize('loss,qty', [(5, 1), (12, 1), (12, 0.4)])
def test_close_before_liquidation(ledger, side, direction, loss, qty):
    caller, ticker, _ = ledger
    create(caller)
    opened = paper.trade(caller, '123456', 'swap', 'BTC', 'open_' + side, 1, 'open-negative', leverage=10)
    cash = opened['account']['cash']
    price = 100 - direction * loss
    ticker.update(price=price, bid=price, ask=price)
    result = paper.trade(caller, '123456', 'swap', 'BTC', 'close_' + side, qty, 'close-negative')
    assert result['account']['positions'] == []
    assert result['account']['cash'] == pytest.approx(cash + max(10 - loss - price * 0.001, 0))
    events = list(reversed(paper.history(caller, '123456')))
    exits = [e for e in events if e['kind'] in ('liquidation', 'close_' + side)]
    assert exits[0]['kind'] == 'close_' + side
    assert len(exits) == (2 if qty < 1 else 1)
    if loss == 12:
        assert result['fill']['fee'] == 0 and result['fill']['realized_pnl'] == -10 * qty
    assert paper.trade(caller, '123456', 'swap', 'BTC', 'close_' + side, qty, 'close-negative') == result


def test_flat_zero_can_reset_after_manual_loss(ledger):
    caller, ticker, _ = ledger
    create(caller)
    paper.trade(caller, '123456', 'swap', 'BTC', 'open_long', 1, 'open-liquidated', leverage=10)
    paper.admin_update('qqbot', '123456', paper.AccountUpdate(cash=0))
    ticker.update(price=88, bid=88, ask=88)
    result = paper.trade(caller, '123456', 'swap', 'BTC', 'close_long', 1, 'close-liquidated')
    assert result['account_status'] == 'bankrupt' and result['can_reset']
    assert life.reset(caller, '123456', 'reset-negative')['account_epoch'] == 1
