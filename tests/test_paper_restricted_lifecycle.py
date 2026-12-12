from backend.mcp.paper_lifecycle import projection, apply_cash_flow, authorize_action, StateError
import pytest


def test_contract_and_inflow():
    account = dict(
        account_status="restricted",
        interest_due=7,
        cash=-7,
        positions={"x": {}},
        spot={},
        debt=1000,
        account_epoch=0,
    )
    state = projection(account)
    assert (
        state["allowed_actions"]
        == (
            "close_long close_short sell place_exit edit_exit cancel_order set_protection "
            "reduce_margin repay receive_transfer"
        ).split()
    )
    assert (
        state["recovery_actions"]
        == "close_long close_short sell reduce_margin receive_transfer cancel_order repay".split()
    )
    for action in state["allowed_actions"]:
        authorize_action(account, action)
    for (
        action
    ) in "open_long open_short buy place_entry edit_entry add_margin set_leverage borrow transfer_out".split():
        with pytest.raises(StateError, match="尚欠 7 USDT，可平仓、卖币或收款补足。"):
            authorize_action(account, action)
    apply_cash_flow(account, 4)
    assert (account["cash"], account["interest_due"]) == (-3, 3)
    apply_cash_flow(account, 3)
    assert (account["cash"], account["interest_due"]) == (0, 0)


from test_mcp_paper import create, ledger
from test_paper_interest_bankruptcy import clock
from backend.mcp import paper, paper_orders as orders, paper_lifecycle as life, canonical_tools


def test_restricted_entries_pause_and_resume(ledger, clock):
    caller, ticker, _ = ledger
    create(caller, 'a')
    create(caller, 'b')
    paper.bank(caller, 'a', 'borrow', 1000, 'user-borrow')
    paper.trade(caller, 'a', 'swap', 'BTC', 'open_long', 1, 'user-open', leverage=10)
    entry = orders.place(caller, 'a', 'spot', 'ETH', 'buy', 'limit', 'entry-for-later', price=90, amount=1)[
        'order'
    ]
    paper.admin_update('qqbot', 'a', paper.AccountUpdate(cash=3))
    clock[0] += 86400
    with pytest.raises(StateError, match='尚欠 7'):
        paper.bank(caller, 'a', 'borrow', 1, 'refused-at-midnight')
    current = paper.get_account(caller, 'a')
    assert current['interest_due'] == 7
    assert canonical_tools.context(caller, 'a')['allowed_actions'] == ['close', 'edit', 'cancel', 'protect']
    with pytest.raises(StateError):
        orders.edit(caller, 'a', entry['order_id'], 'edit-forbidden', price=80)
    with pytest.raises(StateError):
        paper.trade(caller, 'a', 'swap', 'BTC', 'open_long', 1, 'add-forbidden', leverage=10)
    orders.protection(caller, 'a', 'swap', 'BTC', 'LONG', 'exit-protect', stop_loss=95, take_profit=130)
    ticker.update(price=85, bid=85, ask=85)
    paper.reconcile_instrument('spot', 'ETH/USDT')
    assert paper.get_account(caller, 'a')['reserved_cash'] == entry['reserved_cash']
    clock[0] += 86400
    life.maintenance_finances()
    assert paper.get_account(caller, 'a')['interest_due'] == 17
    life.transfer(caller, 'b', 'a', 117, 'cover-debt')
    paper.reconcile_instrument('spot', 'ETH/USDT')
    view = paper.get_account(caller, 'a')
    assert view['account_status'] == 'active' and view['spot'][0]['amount'] == 1


def test_repaid_principal_retains_accrual_and_bankruptcy_is_direct(ledger, clock):
    caller, _, _ = ledger
    create(caller)
    paper.bank(caller, '123456', 'borrow', 1000, 'half-day-borrow')
    clock[0] += 43200
    paper.bank(caller, '123456', 'repay', 1000, 'half-day-repay')
    paper.admin_update('qqbot', '123456', paper.AccountUpdate(cash=3))
    clock[0] += 43200
    life.maintenance_finances()
    view = paper.get_account(caller, '123456')
    assert view['cash'] == -2 and view['interest_due'] == 2 and view['can_reset']
    assert 'interest_restricted' not in [e['kind'] for e in paper.history(caller, '123456')]


def test_restricted_mcp_preserves_guidance_and_scope(ledger, clock, monkeypatch):
    import asyncio
    from test_mcp_canonical_catalog import server_for

    caller, _, _ = ledger
    create(caller)
    paper.bank(caller, '123456', 'borrow', 1000, 'mcp-test-borrow')
    paper.trade(caller, '123456', 'spot', 'BTC', 'buy', 1, 'mcp-test-buy')
    paper.admin_update('qqbot', '123456', paper.AccountUpdate(cash=3))
    clock[0] += 86400
    life.maintenance_finances()
    server = server_for(caller, monkeypatch)
    args = dict(user_id='123456', action='borrow', amount=1, operation_id='reject-borrow')
    reply = asyncio.run(server.call_tool('paper_bank', args))
    denied = reply.structuredContent
    assert denied['operation_id'] == args['operation_id'] and denied['submitted'] is False
    assert denied['error_code'] == 'paper_account_restricted'
    assert denied['message'] == denied['error'] == '尚欠 7 USDT，可平仓、卖币或收款补足。'
    assert denied['message'] in reply.content[0].text
    readonly = {**caller, 'scopes': ['read']}
    assert (
        canonical_tools.account_state(readonly, user_id='123456', include=['performance'])['allowed_actions'] == []
    )
    batch = asyncio.run(
        server.call_tool(
            'execute_trade_actions',
            dict(
                user_id='123456',
                operation_id='restricted-batch',
                contract_version=3,
                actions=[
                    dict(
                        action='open',
                        side='LONG',
                        amount=1,
                        symbol='BTC/USDT',
                        market_type='spot',
                        order_type='market',
                        reason='blocked',
                    )
                ],
            ),
        )
    ).structuredContent
    assert batch['results'][0]['error_code'] == batch['error_code'] == denied['error_code']
    assert batch['results'][0]['interest_due'] == batch['interest_due'] == 7
