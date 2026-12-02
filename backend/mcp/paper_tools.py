"""Flat QQBot paper MCP contracts, isolated from the live trade dispatcher."""
from __future__ import annotations

from functools import partial
import time
from typing import Annotated, Literal

from pydantic import Field, StrictInt

from . import paper, service
from .resilience import run
from .tools import Amount, OperationId, Price, _register

UserId = Annotated[str, Field(pattern=r'^[a-zA-Z0-9_.:@-]{1,100}$', description='Stable external user ID as a STRING, e.g. the authenticated QQ sender ID. Always use the sender ID supplied by the trusted bot, never an ID invented by the model.')]
Leverage = Annotated[StrictInt, Field(ge=1, le=125)]
MarketType = Literal['spot', 'swap']

PAPER_TOOL_CATALOG = [
    {'name': name, 'scope': scope, 'description': description}
    for name, scope, description in [
        ('get_paper_config', 'read', 'Read paper defaults and supported actions'),
        ('create_paper_account', 'trade', 'Create or retrieve a user paper account without resetting funds'),
        ('get_paper_account', 'read', 'Read balances, debt, holdings and last observed positions for a user'),
        ('get_paper_market', 'read', 'Read public spot/perpetual ticker and candles without exchange credentials'),
        ('paper_trade', 'trade', 'Immediately simulate a market fill at public bid/ask for a user'),
        ('set_paper_leverage', 'trade', 'Set user default leverage for new isolated entries'),
        ('paper_bank', 'trade', 'Borrow USDT or repay debt for a user'),
        ('get_paper_history', 'read', 'Read user trades, borrowing, liquidation and admin adjustment history'),
    ]
]


def register_paper_tools(server):
    async def invoke(function, *args, write=False, tool_name=None, user_id=None, **kwargs):
        caller = service.principal()
        started = time.monotonic()
        ns = caller.get('paper_namespace') if caller.get('key_type') == 'paper' else None
        uid = user_id if user_id is not None else (args[0] if args and isinstance(args[0], str) and function.__name__ not in {'read', 'config'} else None)
        try:
            result = await run('execute' if write else 'read', partial(function, caller, *args, **kwargs), label=function.__name__)
        except Exception as exc:
            if ns:
                from .paper_analytics import record_call
                record_call(ns, caller.get('id'), tool_name or function.__name__, 'error',
                            user_id=uid, duration_ms=(time.monotonic() - started) * 1000, error=str(exc))
            raise
        if ns:
            from .paper_analytics import record_call
            status_val = 'error' if isinstance(result, dict) and result.get('status') in {'failed', 'rejected'} else 'ok'
            record_call(ns, caller.get('id'), tool_name or function.__name__, status_val,
                        user_id=uid, duration_ms=(time.monotonic() - started) * 1000,
                        error=result.get('error') if isinstance(result, dict) and status_val == 'error' else None)
        return result

    async def get_paper_config() -> dict:
        """Start here with a paper key. USDT-only spot and linear perpetual paper trading. User IDs are strings scoped by the key's namespace. Shared intelligence is available through get_news. The key cannot access live profiles. Bank loans use the configured daily simple interest rate; debt remains after liquidation."""
        def config(caller):
            namespace = paper.require(caller)
            return {'paper': True, 'namespace': namespace, 'currency': 'USDT', 'settings': paper.settings(),
                    'spot_actions': ['buy', 'sell'], 'swap_actions': ['open_long', 'open_short', 'close_long', 'close_short'],
                    'order_types': ['market', 'limit', 'stop_loss', 'take_profit'], 'margin_mode': 'isolated', 'amount_units': 'base',
                    'market_data_mode': 'live_public', 'market_data_is_simulated': False, 'execution_mode': 'paper',
                    'bot_user_id': paper.settings()['bot_user_id'],
                    'maintenance_interval_seconds': 15, 'interest_rate': paper.settings()['daily_interest_rate']}
        return await invoke(config, tool_name='get_paper_config')

    async def create_paper_account(user_id: UserId, operation_id: OperationId, name: Annotated[str, Field(max_length=100)] = '') -> dict:
        """Create the user's paper account using configured initial cash. Existing accounts are returned without resetting cash, debt or positions. Use the authenticated QQ sender ID, and a stable operation_id derived from the bot message/event ID."""
        return await invoke(paper.create_account, user_id, operation_id, name, write=True, tool_name='create_paper_account', user_id=user_id)

    async def get_paper_account(user_id: UserId) -> dict:
        """Read this user's paper cash, equity, net equity after debt, spot holdings and isolated LONG/SHORT positions. Mark prices are last observed, with oldest_mark_at. Background valuation/liquidation checks run approximately every 15s plus market/network time; stale marks must not be described as live equity."""
        return await invoke(paper.get_account, user_id, tool_name='get_paper_account', user_id=user_id)

    async def get_paper_market(symbol: str, market_type: MarketType = 'swap', timeframe: str = '1h', limit: Annotated[StrictInt, Field(ge=1, le=200)] = 120,
                               exchange: Literal['binance', 'okx', 'bitget', 'bybit'] | None = None) -> dict:
        """Read REAL public production exchange ticker and OHLCV, NOT simulated/testnet quotes. 'Paper' only describes the execution account. The source, market_data_mode=live_public and market_data_is_simulated=false make this explicit. Discover unknown stock tokens such as MUB with search_paper_symbols first; report token/venue prices accurately rather than claiming they are NASDAQ spot stock quotes. Timeframes: 1m,5m,15m,1h,4h,1d,1w. No exchange API key is needed."""
        def read(caller):
            paper.require(caller)
            from .paper_market import resolve_quote
            return resolve_quote(symbol, market_type, timeframe, limit, exchange)
        return await invoke(read, tool_name='get_paper_market')

    async def paper_trade(user_id: UserId, market_type: MarketType, symbol: str,
                          action: Literal['buy', 'sell', 'open_long', 'open_short', 'close_long', 'close_short'],
                          operation_id: OperationId, amount: Amount | None = None, leverage: Leverage | None = None,
                          quote_amount: Amount | None = None, margin_amount: Amount | None = None, close_all: bool = False,
                          stop_loss: Price | None = None, take_profit: Price | None = None,
                          exchange: Literal['binance', 'okx', 'bitget', 'bybit'] | None = None) -> dict:
        """Execute one simulated market trade at REAL public production exchange bid/ask. Exactly one sizing input: amount in BASE quantity (fee extra); quote_amount in USDT notional (spot buy includes fee; swap entry charges fee extra); margin_amount in USDT total budget for perpetual entry INCLUDING entry fee (effective_margin = margin_amount / (1 + leverage * fee_rate)); or close_all=true for exits. Spot buy/sell never has leverage. Perpetual entries may have leverage and attached stop_loss/take_profit. Prefer execute_trade_actions for v3 orders and OCO protection. A stable operation_id makes identical retries return the original fill without another market request. Paper refers to execution and balances, not to quote authenticity."""
        from .paper_orders import execute_market
        return await invoke(execute_market, user_id, market_type, symbol, action, operation_id, amount=amount, leverage=leverage,
                            quote_amount=quote_amount, margin_amount=margin_amount, close_all=close_all,
                            stop_loss=stop_loss, take_profit=take_profit, exchange_name=exchange, write=True,
                            tool_name='paper_trade', user_id=user_id)

    async def set_paper_leverage(user_id: UserId, leverage: Leverage, operation_id: OperationId) -> dict:
        """Set default leverage for subsequent paper perpetual entries. Does not resize existing isolated margin. Actual maximum is get_paper_config.settings.max_leverage."""
        return await invoke(paper.set_leverage, user_id, leverage, operation_id, write=True, tool_name='set_paper_leverage', user_id=user_id)

    async def paper_bank(user_id: UserId, action: Literal['borrow', 'repay'], amount: Amount, operation_id: OperationId) -> dict:
        """Borrow USDT or repay debt. Borrow adds equal cash and debt; it does not increase net equity. Daily simple interest follows the central bank settings; debt remains after liquidation. Repayment needs enough free cash and cannot exceed debt. Bank limits are configured centrally."""
        return await invoke(paper.bank, user_id, action, amount, operation_id, write=True, tool_name='paper_bank', user_id=user_id)

    async def get_paper_history(user_id: UserId, limit: Annotated[StrictInt, Field(ge=1, le=200)] = 50) -> list[dict]:
        """Read the user's latest paper events, including fills, loans, liquidation and admin adjustments."""
        return await invoke(paper.history, user_id, limit, tool_name='get_paper_history', user_id=user_id)

    functions = {f.__name__: f for f in [get_paper_config, create_paper_account, get_paper_account, get_paper_market,
                                        paper_trade, set_paper_leverage, paper_bank, get_paper_history]}
    for item in PAPER_TOOL_CATALOG:
        _register(server, functions[item['name']], scope=item['scope'])
    from .paper_advanced_tools import register
    register(server)
