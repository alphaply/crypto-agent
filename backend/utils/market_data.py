import ccxt
import pandas as pd
import numpy as np
import os
from dotenv import load_dotenv
import time
import warnings
import backend.database as database
from datetime import datetime, timezone
from backend.utils.logger import setup_logger
from backend.utils.indicators import (
    smart_fmt, calc_ema, calc_emas, calc_rsi, calc_atr,
    calc_macd, calc_adx, calc_vwap,
    calc_bollinger_bands, calculate_vp,
    calculate_smc, calculate_liquidity_sweep_ifvg,
    build_agent_indicator_context, build_spot_indicator_context,
)
import uuid
import math

logger = setup_logger("MarketData")
warnings.filterwarnings("ignore")
load_dotenv()

def _get_exchange_timeout_ms() -> int:
    raw_value = str(os.getenv("EXCHANGE_TIMEOUT_MS", "15000") or "15000").strip()
    try:
        return max(1000, int(raw_value))
    except ValueError:
        logger.warning(f"Invalid EXCHANGE_TIMEOUT_MS={raw_value!r}, falling back to 15000ms")
        return 15000


def _refresh_exclusive_management(tool, symbol):
    """Legacy explicit maintenance helper; account queries never call this."""
    from backend.mcp.resilience import Budget, current_budget, setting
    from backend.utils.position_management import ensure_managed, management_snapshot
    from backend.utils.independent_exits import IndependentExits
    outer = current_budget.get()
    deadline = time.monotonic() + setting('MANAGEMENT_DISCOVERY_BUDGET_SECONDS', 5)
    if outer and outer.deadline is not None:
        deadline = min(deadline, outer.deadline)
    budget = Budget(deadline, uuid.uuid4().hex, 'read', stage='management_discovery')
    token = current_budget.set(budget)
    original_fetch = getattr(tool.exchange, 'fetch', None)

    def bounded_fetch(*args, **kwargs):
        seconds = budget.remaining('management_exchange_read')
        previous = tool.exchange.timeout
        tool.exchange.timeout = max(1, min(previous, int(seconds * 1000)))
        try:
            result = original_fetch(*args, **kwargs)
            budget.remaining('management_exchange_response')
            return result
        finally:
            tool.exchange.timeout = previous

    if original_fetch and hasattr(tool.exchange, 'timeout'):
        tool.exchange.fetch = bounded_fetch
    failure = None
    try:
        ensure_managed(IndependentExits(tool), symbol)
        budget.remaining('management_projection')
    except Exception as exc:
        failure = str(exc)
    finally:
        if original_fetch and hasattr(tool.exchange, 'timeout'):
            tool.exchange.fetch = original_fetch
        current_budget.reset(token)
    try:
        projection = management_snapshot(tool.config_id, symbol)
    except Exception:
        projection = {'policy': 'exclusive_scope', 'scopes': []}
    projection['complete'] = failure is None
    if failure:
        projection['error'] = failure
        for scope in projection.get('scopes', []):
            scope.update(sync_status='partial', error=failure)
    return projection

class MarketTool:
    def __init__(
        self,
        config_id: str = None,
        symbol: str = None,
        proxy_port=None,
        exchange_profile: dict | None = None,
        market_type: str | None = None,
    ):
        """
        初始化交易所连接
        :param config_id: 配置ID（推荐使用，支持多个相同交易对）
        :param symbol: 交易对符号（向后兼容，不推荐）
        :param proxy_port: 本地代理端口 (例如 7890 或 10809), None 为直连
        """
        from backend.config import config as global_config

        # 临时聊天可以直接使用已保存的交易所 Profile；密钥只在服务端传入。
        if exchange_profile:
            profile = dict(exchange_profile)
            exchange_name = str(profile.get('exchange') or 'binance').lower()
            requested_market_type = str(market_type or profile.get('market_type') or 'swap').lower()
            self.config_id = None
            self.symbol = symbol
            api_key = profile.get('api_key')
            secret = profile.get('secret')
            passphrase = profile.get('passphrase')
            cfg = None
        # 优先使用 config_id，如果没有则使用 symbol（向后兼容）
        elif config_id:
            # 通过 config_id 获取完整配置
            cfg = global_config.get_config_by_id(config_id)
            if not cfg:
                raise ValueError(f"未找到配置ID: {config_id}")
            self.config_id = config_id
            self.symbol = cfg.get('symbol')
            exchange_name = str(cfg.get('exchange') or 'binance').lower()
            if exchange_name == 'binance':
                api_key, secret = global_config.get_binance_credentials(config_id=config_id)
                passphrase = None
            else:
                exchange_name, api_key, secret, passphrase = global_config.get_exchange_credentials(config_id=config_id)
            mode = cfg.get('mode', 'STRATEGY').upper()
            requested_market_type = str(market_type or cfg.get('market_type', 'swap')).lower()
            if mode == 'SPOT_DCA':
                requested_market_type = 'spot'
        elif symbol:
            # 向后兼容：使用 symbol 查询
            logger.warning(f"⚠️ 使用 symbol 初始化已过时，建议使用 config_id")
            self.config_id = None
            self.symbol = symbol
            exchange_name = 'binance'
            api_key, secret = global_config.get_binance_credentials(symbol=symbol)
            passphrase = None
            cfg = None
            requested_market_type = str(market_type or 'swap').lower()
        else:
            raise ValueError("必须提供 config_id、symbol 或 exchange_profile")

        if not api_key or not secret:
            raise ValueError(f"未找到交易所API配置 (config_id={config_id}, symbol={symbol})")

        if exchange_name not in {'binance', 'okx'}:
            raise ValueError(f"暂不支持交易所: {exchange_name}")
        if requested_market_type not in {'spot', 'swap'}:
            raise ValueError(f"暂不支持市场类型: {requested_market_type}")
        if exchange_name == 'okx' and not passphrase:
            raise ValueError("OKX 配置缺少 passphrase")

        self.exchange_name = exchange_name
        self.market_type = requested_market_type
        self.runtime_config = dict(cfg or {})

        config = {
            'apiKey': api_key,
            'secret': secret,
            'enableRateLimit': True,
            'timeout': _get_exchange_timeout_ms(),
            'options': {
                'defaultType': requested_market_type,
                'adjustForTimeDifference': True,
                'recvWindow': global_config.DEFAULT_RECVWINDOW,
            }
        }
        if exchange_name == 'okx':
            config['password'] = passphrase

        if (exchange_name == 'binance' and cfg
                and cfg.get('mcp_symbol_scope', cfg.get('symbol_scope')) == 'all'
                and cfg.get('position_management_policy') == 'visible_first_claim'):
            # Account-wide discovery is already authorized by this profile.
            # CCXT otherwise rejects the no-symbol request before sending it.
            config['options']['warnOnFetchOpenOrdersWithoutSymbol'] = False

        if proxy_port:
            config['proxies'] = {
                'http': f'http://127.0.0.1:{proxy_port}',
                'https': f'http://127.0.0.1:{proxy_port}',
            }

        if exchange_name == 'okx':
            self.exchange = ccxt.okx(config)
        elif requested_market_type == 'spot':
            self.exchange = ccxt.binance(config)
        else:
            self.exchange = ccxt.binanceusdm(config)

        # All callers use process-local bounded public metadata. Mutable
        # clients/account transports remain independent of that public key.
        from backend.mcp.resilience import current_budget
        mcp_budget = current_budget.get()
        if mcp_budget:
            from backend.mcp.exchange_runtime import account_key, install_transport, load_catalogue
            self.mcp_account_key = account_key(exchange_name, requested_market_type,
                                               [api_key, secret, passphrase, proxy_port])
            install_transport(self.exchange, self.mcp_account_key)
        else:
            from backend.mcp.exchange_runtime import account_key, install_transport
            install_transport(self.exchange, account_key(exchange_name, requested_market_type,
                                                         [api_key, secret, passphrase, proxy_port]))
        try:
            from backend.mcp.exchange_runtime import load_catalogue
            self.market_observed_at = load_catalogue(self.exchange, market_type=requested_market_type)
            logger.info(
                f"✅ 交易所连接成功 [exchange={exchange_name}, market={requested_market_type}, "
                f"config_id={config_id}, symbol={self.symbol}]"
            )
        except Exception as e:
            # Missing or over-budget metadata is not an initialized client.
            # Do not expose signed URLs or admit writes with partial metadata.
            raise

    def list_symbols(self, market_type: str | None = None):
        """Return active exchange symbols for an autocomplete catalogue without exposing credentials."""
        requested_market_type = str(market_type or self.market_type or 'spot').lower()
        if requested_market_type not in {'spot', 'swap'}:
            raise ValueError(f"暂不支持市场类型: {requested_market_type}")
        if not self.exchange.markets:
            from backend.mcp.exchange_runtime import load_catalogue
            load_catalogue(self.exchange, market_type=requested_market_type)

        records = []
        for market in self.exchange.markets.values():
            if market.get('active') is False:
                continue
            is_match = bool(market.get('spot')) if requested_market_type == 'spot' else bool(market.get('swap'))
            if not is_match:
                continue
            symbol = str(market.get('symbol') or '')
            base = str(market.get('base') or '')
            quote = str(market.get('quote') or '')
            if not symbol or not base:
                continue
            records.append(
                {
                    'symbol': symbol,
                    'base': base,
                    'quote': quote,
                    'market_type': requested_market_type,
                    'display_name': f"{symbol} · {requested_market_type.upper()}",
                }
            )

        preferred_quotes = {'USDT': 0, 'USDC': 1, 'FDUSD': 2, 'USD': 3}
        records.sort(key=lambda item: (preferred_quotes.get(item['quote'], 9), item['symbol']))
        return records

    def close(self):
        from backend.mcp.exchange_runtime import close_runtime_client
        exchange = getattr(self, 'exchange', None)
        return close_runtime_client(exchange) if exchange is not None else True

    def __del__(self):
        try:
            self.close()
        except Exception:
            # Interpreter shutdown can already have removed module globals.
            pass

    # ==========================================
    # 0. 基础工具 (衍生数据获取)
    # ==========================================

    @staticmethod
    def _safe_float(value, default=0.0):
        try:
            if value is None or value == "":
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _order_position_side(order):
        info = order.get("info") or {}
        return str(info.get("positionSide") or order.get("positionSide") or "BOTH").upper()

    @classmethod
    def _order_effective_price(cls, order, prefer_stop=False):
        info = order.get("info") or {}
        if prefer_stop:
            return cls._safe_float(order.get("stopPrice") or info.get("stopPrice") or info.get("triggerPrice"))
        return cls._safe_float(order.get("price"))

    @classmethod
    def _order_remaining_amount(cls, order):
        info = order.get("info") or {}
        amount = cls._safe_float(order.get("remaining"))
        if amount > 0:
            return amount
        amount = cls._safe_float(order.get("amount"))
        if amount > 0:
            return amount
        return cls._safe_float(info.get("origQty") or info.get("qty"))

    @staticmethod
    def _same_price(left, right):
        left = float(left or 0)
        right = float(right or 0)
        return left > 0 and right > 0 and abs(left - right) <= max(1e-12, abs(left) * 1e-10)

    @staticmethod
    def _cancel_response_status(response):
        info = response.get("info") if isinstance(response, dict) else {}
        status = response.get("status") if isinstance(response, dict) else None
        return str(status or (info or {}).get("status") or "").lower()

    @classmethod
    def _cancel_response_is_success(cls, response):
        status = cls._cancel_response_status(response)
        if not status:
            return True
        return status in {"canceled", "cancelled"}

    def _cancel_real_order_with_fallbacks(self, order_id, symbol, prefer_trigger=False):
        """Cancel regular or trigger orders, treating closed/filled responses as fallback signals."""
        param_candidates = (
            [{"trigger": True}, {"stop": True}, {}]
            if prefer_trigger
            else [{}, {"trigger": True}, {"stop": True}]
        )
        attempts = []
        last_error = None

        for params in param_candidates:
            try:
                response = self.exchange.cancel_order(order_id, symbol, params=params)
                status = self._cancel_response_status(response)
                attempts.append((params, status or "unknown"))
                if self._cancel_response_is_success(response):
                    logger.info(f"✅ [CANCEL] 撤单成功: {order_id} params={params or '{}'}")
                    return response
                logger.warning(
                    f"⚠️ [CANCEL] 撤单返回非取消状态，继续尝试其他模式: "
                    f"{order_id} status={status} params={params or '{}'}"
                )
            except Exception as exc:
                last_error = exc
                attempts.append((params, str(exc)))
                logger.warning(
                    f"⚠️ [CANCEL] 撤单尝试失败，继续尝试其他模式: "
                    f"{order_id} params={params or '{}'} error={exc}"
                )

        attempt_text = "; ".join(f"params={params or '{}'} -> {result}" for params, result in attempts)
        if last_error:
            raise RuntimeError(f"撤单失败: {order_id}; attempts: {attempt_text}") from last_error
        raise RuntimeError(f"撤单失败: {order_id}; attempts: {attempt_text}")

    def _fetch_merge_candidate_orders(self, symbol, is_trigger_order):
        orders = []
        try:
            orders.extend(self.exchange.fetch_open_orders(symbol))
        except Exception as e:
            logger.warning(f"Fetch regular orders for merge failed: {e}")

        if is_trigger_order:
            try:
                orders.extend(self.exchange.fetch_open_orders(symbol, params={"trigger": True}))
            except Exception as e:
                logger.warning(f"Fetch trigger orders for merge failed: {e}")
        return orders

    def _merge_same_price_real_orders(self, symbol, side, amount, price, position_side, order_type):
        """Merge same-symbol, same-side, same-price live orders before creating a new one."""
        target_price = self._safe_float(price)
        target_amount = self._safe_float(amount)
        if target_amount <= 0 or target_price <= 0:
            return target_amount, []

        order_type_text = str(order_type or "").upper()
        is_trigger_order = "STOP" in order_type_text or "TAKE_PROFIT" in order_type_text
        target_side = str(side or "").lower()
        target_position_side = str(position_side or "BOTH").upper()
        merged_order_ids = []

        for order in self._fetch_merge_candidate_orders(symbol, is_trigger_order):
            order_id = str(order.get("id") or order.get("order_id") or "")
            if not order_id:
                continue
            if str(order.get("side") or "").lower() != target_side:
                continue
            if self._order_position_side(order) != target_position_side:
                continue

            existing_type = str(order.get("type") or (order.get("info") or {}).get("type") or "").upper()
            existing_is_trigger = "STOP" in existing_type or "TAKE_PROFIT" in existing_type
            if existing_is_trigger != is_trigger_order:
                continue

            existing_price = self._order_effective_price(order, prefer_stop=is_trigger_order)
            if not self._same_price(existing_price, target_price):
                continue

            existing_amount = self._order_remaining_amount(order)
            if existing_amount <= 0:
                continue

            try:
                self._cancel_real_order_with_fallbacks(order_id, symbol, prefer_trigger=is_trigger_order)
                target_amount += existing_amount
                merged_order_ids.append(order_id)
                try:
                    with database.get_db_conn() as conn:
                        conn.execute(
                            "UPDATE orders SET status = 'CANCELLED' WHERE order_id = %s AND status = 'OPEN'",
                            (order_id,),
                        )
                        conn.commit()
                except Exception as db_error:
                    logger.warning(f"Order merge local status update failed for {order_id}: {db_error}")
                logger.info(
                    f"🔗 [ORDER-MERGE] merged existing order {order_id}: "
                    f"{target_position_side} {target_side} {existing_amount} @ {target_price}"
                )
            except Exception as e:
                logger.warning(f"Order merge skipped for {order_id}: cancel failed: {e}")

        return target_amount, merged_order_ids

    def _fetch_market_derivatives(self, symbol):
        """获取资金费率、持仓量、多空比、爆仓量等衍生品数据"""
        try:
            funding_rate = 0
            try:
                fr_data = self.exchange.fetch_funding_rate(symbol)
                funding_rate = float(fr_data.get('fundingRate', 0))
            except:
                ticker = self.exchange.fetch_ticker(symbol)
                funding_rate = float(ticker.get('info', {}).get('lastFundingRate', 0))

            try:
                oi_data = self.exchange.fetch_open_interest(symbol)
                oi = float(oi_data.get('openInterestAmount', 0))
            except:
                oi = 0
                
            ticker = self.exchange.fetch_ticker(symbol)
            quote_vol = float(ticker.get('quoteVolume', 0))

            # --- 新增：币安特定深度情绪指标 ---
            binance_sentiment = self._fetch_binance_specific_sentiment(symbol)
                
            return {
                "funding_rate": funding_rate,
                "open_interest": oi,
                "24h_quote_vol": quote_vol,
                **binance_sentiment
            }
        except Exception as e:
            logger.error(f"Derivatives Error: {e}")
            return {"funding_rate": 0, "open_interest": 0, "24h_quote_vol": 0}

    def _fetch_binance_specific_sentiment(self, symbol):
        """
        专门获取币安的多空人数比、大户持仓比等（仅限合约）
        """
        sentiment = {
            "ls_ratio": "N/A",
            "ls_accounts": "N/A",
            "liquidations_24h": "N/A"
        }
        
        # 仅限于 USDM 合约
        if self.exchange.id != 'binanceusdm':
            return sentiment

        try:
            from backend.utils.sentiment_context import ratio_evidence

            clean_symbol = self.exchange.market(symbol)['id']
            sentiment['ratio_details'] = {}
            endpoints = (
                ('ls_accounts', 'fapiDataGetGlobalLongShortAccountRatio', 'longShortRatio'),
                ('ls_ratio', 'fapiDataGetTopLongShortPositionRatio', 'longShortRatio'),
                ('top_ls_accounts', 'fapiDataGetTopLongShortAccountRatio', 'longShortRatio'),
                ('taker_buy_sell_ratio', 'fapiDataGetTakerlongshortRatio', 'buySellRatio'),
            )
            for key, method, field in endpoints:
                try:
                    rows = getattr(self.exchange, method)({'symbol': clean_symbol, 'period': '5m', 'limit': 2})
                    detail = ratio_evidence(rows, field, int(time.time() * 1000))
                except Exception as exc:
                    logger.debug(f'Binance ratio {key} unavailable: {type(exc).__name__}')
                    detail = {'available': False, 'reason': 'fetch failed'}
                sentiment['ratio_details'][key] = detail
                sentiment[key] = detail['value'] if detail['available'] else 'N/A'

            sentiment['oi_change'] = self._compute_oi_change(clean_symbol, int(time.time() * 1000))

        except Exception as e:
            logger.debug(f"Binance Specific Sentiment Fetch Failed: {e}")
            
        return sentiment

    def _compute_oi_change(self, clean_symbol: str, now_ms: int) -> dict:
        """Compute 1h and 4h open-interest percentage changes from Binance USDM history."""
        try:
            rows = self.exchange.fapiDataGetOpenInterestHist({'symbol': clean_symbol, 'period': '1h', 'limit': 5})
        except Exception as exc:
            logger.debug(f'Binance OI history unavailable: {type(exc).__name__}')
            return {'available': False, '1h_pct': None, '4h_pct': None, 'reason': 'fetch failed'}
        points = {}
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            try:
                ts = int(row['timestamp'])
                val = float(row.get('sumOpenInterest', row.get('openInterest')))
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(val) and val > 0 and 0 < ts <= now_ms:
                points[ts] = val
        if not points:
            return {'available': False, '1h_pct': None, '4h_pct': None, 'reason': 'missing or invalid data'}
        latest_ts = max(points)
        if now_ms - latest_ts > 7_200_000:
            return {'available': False, '1h_pct': None, '4h_pct': None, 'reason': 'stale >2h'}
        latest_val = points[latest_ts]
        prev_1h = points.get(latest_ts - 3_600_000)
        prev_4h = points.get(latest_ts - 14_400_000)
        pct_1h = round((latest_val / prev_1h - 1) * 100, 2) if prev_1h and prev_1h > 0 else None
        pct_4h = round((latest_val / prev_4h - 1) * 100, 2) if prev_4h and prev_4h > 0 else None
        return {'available': pct_1h is not None or pct_4h is not None, '1h_pct': pct_1h, '4h_pct': pct_4h}

    # ==========================================
    # 1. 获取数据逻辑
    # ==========================================

    def _check_mock_orders_tp_sl(self, symbol, current_high, current_low, candle_ts_ms=0):
        """检查模拟盘订单是否触及止盈止损并自动平仓"""
        if not self.config_id: return
        from backend.database.independent import MockIndependentTrading
        independent = MockIndependentTrading(self.config_id, symbol)
        snapshot = independent.snapshot()
        if snapshot['positions'] or snapshot['entries'] or snapshot['exits']:
            independent.monitor(current_high, current_low, candle_ts_ms)
        mock_orders = [order for order in database.get_mock_orders(symbol=symbol, config_id=self.config_id)
                       if order.get('execution_mode') != 'independent_exits']
        if not mock_orders: return
        
        for o in mock_orders:
            try:
                # 确保检查的K线晚于订单创建时间
                if candle_ts_ms > 0:
                    order_time_ms = datetime.strptime(o['timestamp'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=database.TZ_CN).timestamp() * 1000
                    if candle_ts_ms <= order_time_ms:
                        continue

                side = o.get('side', '').upper()
                sl = float(o.get('stop_loss') or 0)
                tp = float(o.get('take_profit') or 0)
                entry = float(o.get('price') or 0)
                amount = float(o.get('amount') or 0)
                is_filled = int(o.get('is_filled') or 0)
                
                # 入场检测
                if not is_filled:
                    if 'BUY' in side and current_low <= entry:
                        is_filled = 1
                        database.update_mock_order_filled(o['order_id'])
                        database.save_order_log(
                            o['order_id'],
                            symbol,
                            o['agent_name'],
                            f"ENTRY_{side}",
                            entry,
                            tp,
                            sl,
                            f"[Auto Monitor] Entry filled at {entry} (CandleTS: {candle_ts_ms})",
                            trade_mode="STRATEGY",
                            config_id=self.config_id,
                            amount=amount,
                            status="FILLED",
                            event_type="ENTRY_FILLED",
                            parent_order_id=o['order_id'],
                            is_auto=True,
                        )
                    elif 'SELL' in side and current_high >= entry:
                        is_filled = 1
                        database.update_mock_order_filled(o['order_id'])
                        database.save_order_log(
                            o['order_id'],
                            symbol,
                            o['agent_name'],
                            f"ENTRY_{side}",
                            entry,
                            tp,
                            sl,
                            f"[Auto Monitor] Entry filled at {entry} (CandleTS: {candle_ts_ms})",
                            trade_mode="STRATEGY",
                            config_id=self.config_id,
                            amount=amount,
                            status="FILLED",
                            event_type="ENTRY_FILLED",
                            parent_order_id=o['order_id'],
                            is_auto=True,
                        )
                        
                # 只有入场后才检测止盈止损
                if not is_filled:
                    continue
                
                close_price = 0
                reason = ""
                close_event_type = "AUTO_CLOSE"
                
                if 'BUY' in side:
                    if sl > 0 and current_low <= sl:
                        close_price = sl
                        reason = f"📉 触及止损价 {sl}"
                    elif tp > 0 and current_high >= tp:
                        close_price = tp
                        reason = f"🎯 触及止盈价 {tp}"
                elif 'SELL' in side:
                    if sl > 0 and current_high >= sl:
                        close_price = sl
                        reason = f"📉 触及止损价 {sl}"
                    elif tp > 0 and current_low <= tp:
                        close_price = tp
                        reason = f"🎯 触及止盈价 {tp}"
                        
                if close_price > 0:
                    if sl > 0 and math.isclose(close_price, sl, rel_tol=0, abs_tol=1e-12):
                        close_event_type = "SL_HIT"
                    elif tp > 0 and math.isclose(close_price, tp, rel_tol=0, abs_tol=1e-12):
                        close_event_type = "TP_HIT"
                    realized_pnl = (close_price - entry) * amount * (1 if 'BUY' in side else -1)
                    closed = database.close_mock_order(o['order_id'], close_price=close_price, realized_pnl=realized_pnl)
                    if closed is False:
                        continue
                    if isinstance(closed, dict):
                        realized_pnl, amount = closed['realized_pnl'], closed['amount']
                    logger.info(f"⚡ [Auto TP/SL] {symbol} 模拟单 {o['order_id']} 自动平仓: {reason}, PnL={realized_pnl:.4f}, candle_ts={candle_ts_ms}")
                    database.save_order_log(
                        o['order_id'],
                        symbol,
                        o['agent_name'],
                        f"CLOSE_{side}",
                        close_price,
                        tp,
                        sl,
                        f"[Auto Monitor] {reason} PnL={realized_pnl:.4f} (CandleTS: {candle_ts_ms})",
                        trade_mode="STRATEGY",
                        config_id=self.config_id,
                        amount=amount,
                        status="CLOSED",
                        event_type=close_event_type,
                        parent_order_id=o['order_id'],
                        is_auto=True,
                        realized_pnl=realized_pnl,
                    )
            except Exception as e:
                logger.error(f"❌ _check_mock_orders_tp_sl error for {o.get('order_id')}: {e}")

    def run_silent_sl_tp(self):
        """[Phase 3] 仅执行盈亏检测，不运行策略。由调度器每分钟触发，实现实时止盈止损。
        返回一个包含本次检测摘要的 dict，便于调度器/日志消费。
        """
        result = {
            "config_id": self.config_id,
            "symbol": self.symbol,
            "checked": 0,
            "filled": 0,
            "closed": 0,
            "expired": 0,
            "success": False,
            "error": None,
        }
        if not self.config_id or not self.symbol:
            return result
        try:
            # 先清理过期未成交挂单，避免一直占用 OPEN 状态
            try:
                expired = database.auto_close_expired_mock_orders(
                    config_id=self.config_id, symbol=self.symbol
                )
                result["expired"] = int(expired or 0)
                if expired:
                    logger.info(
                        f"🧹 [SilentMonitor] {self.config_id} {self.symbol} 自动取消过期未成交挂单: {expired}"
                    )
            except Exception as exc:
                logger.warning(
                    f"⚠️ [SilentMonitor] 清理过期挂单失败 {self.config_id} {self.symbol}: {exc}"
                )

            # 获取当前活跃挂单数（已入场 + 未入场）
            active_orders = database.get_mock_orders(
                symbol=self.symbol, config_id=self.config_id
            )
            from backend.database.independent import MockIndependentTrading
            independent_snapshot = MockIndependentTrading(self.config_id, self.symbol).snapshot()
            active_orders += independent_snapshot['positions']
            result["checked"] = len(active_orders)

            if not active_orders:
                logger.debug(
                    f"[SilentMonitor] {self.config_id} {self.symbol} 无挂单/持仓，跳过检测"
                )
                result["success"] = True
                return result

            # 获取最近 1 分钟的 K线，用其 High/Low 进行检测
            ohlcv = self.exchange.fetch_ohlcv(self.symbol, '1m', limit=1)
            if ohlcv:
                if len(ohlcv[0]) > 4:
                    result['mark_price'] = float(ohlcv[0][4])
                result['observed_at'] = time.time()
                candle_ts_ms = int(ohlcv[0][0])
                h = float(ohlcv[0][2])
                l = float(ohlcv[0][3])
                before_snapshot = {
                    o["order_id"]: int(o.get("is_filled") or 0) for o in active_orders
                }
                self._check_mock_orders_tp_sl(self.symbol, h, l, candle_ts_ms)

                # 重新拉取查看哪些被标记入场或平仓
                after = database.get_mock_orders(
                    symbol=self.symbol, config_id=self.config_id
                )
                after_map = {o["order_id"]: int(o.get("is_filled") or 0) for o in after}
                filled_count = 0
                for oid, was_filled in before_snapshot.items():
                    now_filled = after_map.get(oid, was_filled)
                    if not was_filled and now_filled:
                        filled_count += 1
                # closed = before active - still active - filled_newly (approximation)
                closed_count = max(len(before_snapshot) - len(after_map), 0)
                result["filled"] = filled_count
                result["closed"] = closed_count
                result["success"] = True
                if filled_count or closed_count:
                    logger.info(
                        f"⚡ [SilentMonitor] {self.config_id} {self.symbol} "
                        f"检测完成: 已入场新增={filled_count}, 平仓数={closed_count}, "
                        f"活跃挂单={len(active_orders)}"
                    )
                else:
                    logger.debug(
                        f"[SilentMonitor] {self.config_id} {self.symbol} 检测完成: 无触发"
                    )
            else:
                logger.warning(
                    f"⚠️ [SilentMonitor] {self.config_id} {self.symbol} 获取 1m K线失败"
                )
        except Exception as e:
            result["error"] = str(e)
            logger.warning(f"⚠️ [SilentMonitor] {self.config_id} 检测失败: {e}")
        return result

    def get_account_status(self, symbol, is_real=False, agent_name=None, config_id=None):
        status_data = {
            "balance": 0,
            "available_balance": 0,
            "real_positions": [],
            "real_open_orders": [],
            "mock_open_orders": [],
            "error": None,
            "evidence_state": {},
        }
        
        try:
            if is_real:
                is_spot = (getattr(self, 'market_type', None) == 'spot' or getattr(self.exchange, 'options', {}).get('defaultType') == 'spot')
                try:
                    balance_info = self.exchange.fetch_balance()
                except Exception as exc:
                    balance_info = {}
                    status_data['balance'] = status_data['available_balance'] = None
                    status_data['evidence_state']['balance'] = {'source': 'exchange', 'error': str(exc)}

                quote_asset = symbol.split('/')[1].split(':')[0] if is_spot and '/' in symbol else 'USDT'
                quote_balance = balance_info.get(quote_asset) or balance_info.get(quote_asset.lower()) or {}
                
                # 兼容性处理：尝试从不同可能的路径获取 USDT 余额
                # ccxt 在 fetch_balance() 中通常会统一化结构，但在某些交易所 API 变动时可能失效
                # 账户余额获取逻辑：实盘使用 total (包含持仓保证金和未实现盈亏的一部分，即钱包余额)
                # 总权益 = total + unrealized_pnl (标准合约计算公式)
                usdt_total = 0
                if quote_balance.get('total') is not None:
                    usdt_total = float(quote_balance['total'])
                else:
                    usdt_total = float((balance_info.get('total') or {}).get(quote_asset) or 0)

                # Prompt 专用可用余额（free），用于交易决策资金约束。
                usdt_available = 0
                if quote_balance.get('free') is not None:
                    usdt_available = float(quote_balance['free'])
                else:
                    usdt_available = float((balance_info.get('free') or {}).get(quote_asset) or 0)
                
                if not status_data['evidence_state'].get('balance', {}).get('error'):
                    status_data["balance"] = usdt_total
                    status_data["available_balance"] = usdt_available
                status_data['quote_asset'] = quote_asset
                logger.debug(f"[{symbol}] Balance(total)={usdt_total:.4f}, Balance(available)={usdt_available:.4f}")
                
                # 实盘持仓
                try:
                    if is_spot:
                        base_asset = symbol.split('/')[0]
                        base_balance = balance_info.get(base_asset) or balance_info.get(base_asset.lower()) or {}
                        total = float(base_balance.get('total') or (balance_info.get('total') or {}).get(base_asset) or 0)
                        free = float(base_balance.get('free') or (balance_info.get('free') or {}).get(base_asset) or 0)
                        status_data['spot_holdings'] = {'symbol': symbol, 'base_asset': base_asset, 'total': total, 'free': free}
                        status_data['real_positions'] = [
                            {'symbol': symbol, 'side': 'SPOT', 'amount': total, 'available_amount': free,
                             'entry_price': None, 'unrealized_pnl': None, 'market_type': 'spot',
                             'scope': 'exchange_account'}
                        ] if total > 0 else []
                    else:
                        from backend.app.services.dashboard_observations import fetch_positions
                        all_positions = fetch_positions(self.exchange,symbol,getattr(self,'runtime_config',{}))
                        real_positions = [
                            {
                                'symbol': p['symbol'],
                                'side': str(p.get('side', '')).upper(), # 'LONG' or 'SHORT'
                                'amount': float(p['contracts']) * float(p.get('contractSize') or 1),
                                'entry_price': float(p['entryPrice']),
                                'unrealized_pnl': float(p.get('unrealizedPnl') or 0)
                            } for p in all_positions if float(p['contracts']) > 0
                        ]
                        status_data["real_positions"] = real_positions
                        modes = {p.get('hedged') for p in all_positions if p.get('hedged') is not None}
                        status_data['hedged'] = next(iter(modes)) if len(modes) == 1 else None
                    status_data['evidence_state']['positions'] = {'source': 'exchange', 'observed_at': time.time()}
                except Exception as e:
                    logger.warning(f"Fetch real positions error (maybe spot market?): {e}")
                    status_data["real_positions"] = []
                    status_data["error"] = "Failed to refresh real positions"
                    status_data['evidence_state']['positions'] = {'source': 'exchange', 'error': str(e)}

                # 实盘挂单
                try:
                    # 1. 获取常规挂单 (LIMIT, etc.)
                    regular_orders, trigger_orders = [], []
                    try:
                        regular_orders = [{**row, '_channel': 'regular'} for row in self.exchange.fetch_open_orders(symbol)]
                    except Exception as exc:
                        status_data['evidence_state']['orders'] = {'source': 'exchange', 'error': str(exc)}
                    trigger_errors = []
                    if not is_spot:
                        from backend.utils.position_adoption import OKX_ALGO_ORDER_TYPES
                        kinds = OKX_ALGO_ORDER_TYPES if getattr(self.exchange, 'id', None) == 'okx' else [None]
                        for kind in kinds:
                            params = {'trigger': True, **({'ordType': kind} if kind else {})}
                            try:
                                trigger_orders.extend({**row, '_channel': 'algo'} for row in self.exchange.fetch_open_orders(symbol, params=params))
                            except Exception as exc:
                                trigger_errors.append({'channel': kind or 'algo', 'error': str(exc)})
                        if trigger_errors:
                            status_data['evidence_state']['trigger_orders'] = {'source': 'exchange', 'error': 'Some conditional order channels are unavailable', 'channels': trigger_errors}
                    all_orders = regular_orders + trigger_orders
                    logger.debug(f'[{symbol}] Fetched {len(regular_orders)} regular and {len(trigger_orders)} conditional orders')
                    filtered_orders = []
                    seen_order_keys = set()
                    for o in all_orders:
                        # 从 exchange 的原始响应中提取 positionSide (针对币安 USDM)
                        # ccxt 统一结构中通常在 o['info']['positionSide']
                        info = o.get('info', {})
                        key = (o['_channel'], str(o.get('id')))
                        if key in seen_order_keys:
                            continue
                        seen_order_keys.add(key)
                        pos_side = str(info.get('positionSide') or info.get('posSide') or 'BOTH').upper()
                        
                        # 核心修复：处理条件单 (STOP_MARKET, TAKE_PROFIT_MARKET 等)
                        # 这些订单在 fetch_open_orders 中 price 为 0 或 None，实际价格在 stopPrice 中
                        order_type = str(info.get('orderType') or info.get('type') or info.get('ordType') or o.get('type') or '').upper()
                        normalized_type = str(o.get('type') or order_type).lower()
                        if normalized_type in {'limit', 'market'} and (o.get('triggerPrice') or o.get('stopPrice')):
                            normalized_type = ('take_profit_' if 'TAKE_PROFIT' in order_type else 'stop_') + normalized_type
                        
                        # 安全转换 float
                        def safe_float(val, default=0.0):
                            try:
                                if val is None: return default
                                return float(val)
                            except:
                                return default

                        price = safe_float(o.get('price'))
                        # 尝试从多个地方获取数量：ccxt 标准字段 -> info['origQty'] -> info['qty']
                        amount = safe_float(o.get('amount') or info.get('origQty') or info.get('qty'))
                        market = self.exchange.market(symbol) if hasattr(self.exchange, 'market') else {}
                        if market.get('contract'):
                            amount *= float(market.get('contractSize') or 1)
                        
                        # 特殊处理：如果是全平委托 (closePosition: true)，数量会显示为 0
                        # 此时我们需要从持仓中找到实际对应的数量，否则 Agent 看到数量为 0 会误判从而撤销并重新挂单
                        close_all = str(info.get('closePosition', '')).lower() == 'true' or str(info.get('closeFraction') or '') == '1'
                        if close_all and pos_side in {'BOTH', 'NET'}:
                            pos_side = 'LONG' if o.get('side') == 'sell' else 'SHORT'
                        if amount == 0 and close_all:
                            for pos in status_data.get("real_positions", []):
                                if pos["side"] == pos_side.upper():
                                    amount = pos["amount"]
                                    break
                        
                        # 尝试从多个位置获取触发价 (stopPrice)
                        stop_price = safe_float(o.get('triggerPrice') or o.get('stopLossPrice') or o.get('takeProfitPrice') or o.get('stopPrice') or info.get('stopPrice') or info.get('triggerPrice') or info.get('slTriggerPx') or info.get('tpTriggerPx'))
                        
                        # 如果是条件单且价格为0，则使用触发价作为显示价格
                        if price == 0 and stop_price > 0:
                            price = stop_price
                        
                        # 增强类型显示
                        display_type = order_type
                        if 'STOP' in order_type: display_type = "STOP"
                        if 'TAKE_PROFIT' in order_type: display_type = "TP"
                        if info.get('slTriggerPx') or o.get('stopLossPrice'): display_type = 'STOP'
                        if info.get('tpTriggerPx') or o.get('takeProfitPrice'): display_type = 'TP'

                        filtered_orders.append({
                            'symbol': symbol,
                            'order_id': str(o.get('id')),
                            'side': o.get('side', '').lower(),
                            'pos_side': pos_side.upper(), # 'LONG', 'SHORT' or 'BOTH'
                            'type': display_type,
                            'price': price,
                            'amount': amount,
                            'status': o.get('status')
                        })
                        filtered_orders[-1].update(
                            exchange_channel=o['_channel'], observed_at=time.time(),
                            order_type=normalized_type, trigger_price=stop_price or None,
                            quantity_mode='all' if close_all else 'fixed',
                            remaining=(float(o['remaining']) * float(market.get('contractSize') or 1)
                                       if o.get('remaining') is not None and not close_all else None),
                        )
                    status_data["real_open_orders"] = filtered_orders
                    status_data['evidence_state'].setdefault('orders', {'source': 'exchange', 'observed_at': time.time()})
                    status_data['orders_complete'] = not status_data['evidence_state'].get('orders', {}).get('error') and not trigger_errors
                except Exception as e:
                    logger.warning(f"Fetch real orders error: {e}")
                    status_data["error"] = "Failed to refresh real open orders"
                    status_data['evidence_state']['orders'] = {'source': 'exchange', 'error': str(e)}
            else:
                # 模拟模式
                # 获取策略沙盒内的资金（破产会自动重置回10000并在数据库记1笔failures）
                mock_acc = database.get_mock_account(config_id or agent_name, symbol)
                status_data["balance"] = mock_acc.get('balance', 10000.0)
                
                # 同时传入 config_id 和 agent_name 以获得最佳兼容性
                status_data["mock_open_orders"] = database.get_mock_orders(symbol, agent_name=agent_name, config_id=config_id)
                from backend.database.independent import MockIndependentTrading
                independent_snapshot = MockIndependentTrading(config_id or agent_name, symbol).snapshot()
                status_data['mock_open_orders'] += independent_snapshot['positions']
                status_data['independent_exits'] = independent_snapshot
                reserved_value = sum(
                    float(o.get('price', 0) or 0) * float(o.get('amount', 0) or 0)
                    for o in status_data['mock_open_orders']
                )
                status_data["available_balance"] = max(float(status_data["balance"] or 0) - reserved_value, 0.0)
                
        except Exception as e:
            logger.error(f"Account Status Error: {e}")
            status_data["error"] = str(e)
        
        if is_real:
            try:
                from backend.app.services.stats_service import _local_management_projection, _management_order_metadata, _management_position_metadata
                from backend.utils.position_management import resource_management_status
                from backend.utils.execution_ledger import account_scope
                projection, records = _local_management_projection(self.config_id, symbol, self.runtime_config, account_scope(self.exchange, self.config_id))
                projection['resource_states'] = {side: resource_management_status(self, symbol, side) for side in (
                    ['SPOT'] if is_spot else ['LONG', 'SHORT'])}
                if not status_data.get('management', {}).get('error'):
                    status_data['management'] = projection
                status_data['real_positions'] = _management_position_metadata(status_data['real_positions'], status_data['management'])
                for row in status_data['real_open_orders']:
                    row['qualified_order_id'] = row['exchange_channel'] + ':' + row['order_id']
                    row['exchange_order_id'] = row['order_id']
                    row['order_id'] = row['qualified_order_id']
                status_data['real_open_orders'] = [_management_order_metadata(row, records, status_data['management']) for row in status_data['real_open_orders']]
            except Exception as exc:
                status_data.setdefault('management', {'policy': 'visible_first_claim', 'scopes': []}).update(complete=False, error=str(exc))
        return status_data

    def _fetch_live_quote(self, symbol: str) -> dict:
        """Read the configured market's last trade independently of closed candles."""
        quote = {
            'available': False, 'price': None, 'symbol': symbol,
            'exchange': getattr(getattr(self, 'exchange', None), 'id', None),
            'source': 'ticker.last', 'exchange_timestamp_ms': None,
        }
        try:
            ticker = self.exchange.fetch_ticker(symbol)
            price = float(ticker['last'])
            if not math.isfinite(price) or price <= 0:
                raise ValueError('Invalid last trade price')
            quote.update(available=True, price=price)
            timestamp = ticker.get('timestamp')
            if isinstance(timestamp, (int, float)) and math.isfinite(timestamp) and timestamp > 0:
                quote['exchange_timestamp_ms'] = int(timestamp)
        except Exception as exc:
            quote['error'] = type(exc).__name__
            logger.warning('Live quote unavailable for %s (%s)', symbol, type(exc).__name__)
        quote['fetched_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
        return quote

    def get_market_analysis(self, symbol, mode='STRATEGY', timeframes=None):
        """
        全量获取市场数据的主入口
        """
        spot_profile = str(mode).upper() == 'SPOT_DCA' or getattr(self, 'market_type', None) == 'spot'
        hourly_profile = (getattr(self, 'runtime_config', {}) or {}).get('market_profile') == 'hourly'
        if timeframes is None and spot_profile:
            from backend.utils.spot_portfolio import SPOT_MARKET_TIMEFRAMES
            timeframes = list(SPOT_MARKET_TIMEFRAMES)
        if timeframes is None:
            try:
                from backend.config import config as runtime_config

                timeframes = list(getattr(runtime_config, "market_timeframes", None) or [])
            except Exception:
                timeframes = []
            if not timeframes:
                timeframes = ['15m', '1h', '4h', '1d', '1w']

        final_output = {
            "symbol": symbol,
            "timestamp": int(time.time()),
            "analysis": {},
            "sentiment": {} if spot_profile else self._fetch_market_derivatives(symbol),
            "indicator_profile": 'spot_long_term' if spot_profile else 'perpetual',
        }

        logger.info(f"📊 Fetching {symbol} market data ({mode} mode: {timeframes})...")

        for tf in timeframes:
            logger.debug(f"  → Processing timeframe: {tf}")
            data = (self.process_timeframe(symbol, tf, profile='spot') if spot_profile else
                    self.process_timeframe(symbol, tf, profile='hourly') if hourly_profile else self.process_timeframe(symbol, tf))
            if data:
                final_output["analysis"][tf] = data
                logger.debug(f"  ✅ {tf} data collected (price: {data.get('price', 'N/A')})")
            else:
                logger.warning(f"  ⚠️ {tf} data is None, skipping")

        # Fetch after indicator calculation so the prompt gets a recent quote,
        # never the close of a historical candle masquerading as current price.
        final_output['live_quote'] = self._fetch_live_quote(symbol)
        logger.info(f"✅ Market analysis complete. Collected {len(final_output['analysis'])} timeframes")
        return final_output

    # VP 回看长度按周期自适应
    VP_LENGTH_MAP = {
        '1M': 24,
        '5m': 576,   # ~2 天
        '15m': 384,  # ~4 天
        '30m': 360,  # ~7 天
        '1h': 360,   # ~15 天
        '4h': 180,   # ~30 天
        '1d': 120,   # ~4 个月
        '1w': 52,    # ~1 年
    }

    # VWAP 仅在日内周期有效
    VWAP_VALID_TFS = {'1m', '5m', '15m', '30m', '1h'}
    AGENT_CANDLE_LIMIT = 10

    def process_timeframe(self, symbol, tf, profile=None):
        """Calculate with full history; expose only the latest 10 closed candles to agents."""
        try:
            logger.debug(f"    🔍 [{tf}] Fetching OHLCV data for {symbol}...")
            spot_profile = profile == 'spot' or getattr(self, 'market_type', None) == 'spot'
            hourly_profile = profile == 'hourly'
            candle_limit = {'1h': 24, '4h': 12, '1d': 7}.get(tf, 10) if hourly_profile else self.AGENT_CANDLE_LIMIT
            fetch_limit = 600 if spot_profile or hourly_profile else (60 if tf == '1M' else 1000)
            min_bars = 1 if spot_profile else (12 if tf == '1M' else (52 if tf == '1w' else 200))
            ohlcv = self.exchange.fetch_ohlcv(symbol, tf, limit=fetch_limit)
            if not ohlcv or len(ohlcv) < min_bars:
                logger.warning(f"    ⚠️ [{tf}] Insufficient OHLCV data: {len(ohlcv) if ohlcv else 0} candles (need >= {min_bars})")
                return None

            logger.debug(f"    ✅ [{tf}] Got {len(ohlcv)} candles, calculating indicators...")
            df = pd.DataFrame(ohlcv, columns=['time', 'open', 'high', 'low', 'close', 'volume'])
            numeric = ['open', 'high', 'low', 'close', 'volume']
            df[numeric] = df[numeric].apply(pd.to_numeric, errors='coerce')
            df['time'] = pd.to_datetime(pd.to_numeric(df['time'], errors='coerce'), unit='ms', errors='coerce')
            valid = (df['time'].notna() & df[numeric].notna().all(axis=1)
                     & df[numeric].apply(lambda col: col.map(lambda value: math.isfinite(value))).all(axis=1)
                     & (df[['open', 'high', 'low', 'close']] > 0).all(axis=1)
                     & (df['volume'] >= 0)
                     & (df['high'] >= df[['open', 'close', 'low']].max(axis=1))
                     & (df['low'] <= df[['open', 'close', 'high']].min(axis=1)))
            invalid_count = int((~valid).sum())
            df = df.loc[valid].copy()
            duplicate_count = int(df['time'].duplicated().sum())
            df = df.sort_values('time').drop_duplicates('time', keep='last').reset_index(drop=True)
            now_utc = pd.Timestamp.now(tz='UTC').tz_localize(None)
            durations = {'1m': 60, '5m': 300, '15m': 900, '30m': 1800, '1h': 3600,
                         '4h': 14400, '1d': 86400, '1w': 604800}
            close_times = (df['time'] + pd.DateOffset(months=1) if tf == '1M'
                           else df['time'] + pd.to_timedelta(durations[tf], unit='s'))
            forming_count = int((close_times > now_utc).sum())
            df = df.loc[close_times <= now_utc].reset_index(drop=True)
            if len(df) < min_bars:
                return None
            last_closed_at = (df['time'].iloc[-1] + pd.DateOffset(months=1) if tf == '1M'
                              else df['time'].iloc[-1] + pd.Timedelta(seconds=durations[tf]))
            quality = {
                'basis': 'closed_candles_only', 'last_closed_at': str(last_closed_at) + ' UTC',
                'forming_candles_excluded': forming_count, 'bars': len(df),
                'display_bars': min(candle_limit, len(df)),
                'observed_at': str(now_utc.floor('s')) + ' UTC',
                'invalid_candles_excluded': invalid_count,
                'duplicate_candles_excluded': duplicate_count,
                'gap_count': int((df['time'] > df['time'].shift(1) + (
                    pd.DateOffset(months=1) if tf == '1M' else pd.Timedelta(seconds=durations[tf])
                )).sum()),
                'indicator_method': 'SMA-seeded Wilder RSI/ATR/ADX',
                'age_seconds': max(0, int((now_utc - last_closed_at).total_seconds())),
                'stale': (now_utc - last_closed_at).total_seconds() > durations.get(tf, 2678400) * 2,
                'ema_warmup_bars': {str(span): len(df) for span in (20, 50, 100, 200) if len(df) < span * 3},
            }
            if spot_profile:
                quality['indicator_method'] = 'EMA20/50/200; SMA-seeded Wilder RSI14/ATR14'
                quality['ema_warmup_bars'] = {str(span): len(df) for span in (20, 50, 200) if len(df) < span * 3}
                quality['display_bars'] = min(5, len(df))
                result = build_spot_indicator_context(df, {'4h': 180, '1d': 365, '1w': 52}.get(tf, 180))
                result['data_quality'] = quality
                for field in ('open', 'high', 'low', 'close', 'volume'):
                    result[f'recent_{field}s'] = [smart_fmt(value) for value in df[field].tail(5)]
                result['recent_times'] = df['time'].tail(5).dt.strftime('%Y-%m-%d %H:%M').tolist()
                return result
            
            close = df['close']
            high = df['high']
            low = df['low']
            volume = df['volume']
            
            # Note: Removed redundant _check_mock_orders_tp_sl call here because it was using 
            # the entire timeframe's high/low (e.g. 1d high/low) which is incorrect for 
            # real-time monitoring. Monitoring is now handled by run_silent_sl_tp() 
            # in the unified backend scheduler on a 1-minute basis.
            
            # ================= 精简指标计算 =================
            # 1. Keep full-history EMA values independent of the visible candle window.
            emas = calc_emas(close, (20, 50, 100, 200))
            ema20 = emas[20]
            ema50 = emas[50]
            ema100 = emas[100]
            ema200 = emas[200]
            
            # 2. 动量 (仅保留 RSI，移除 StochRSI/KDJ/CCI)
            rsi = calc_rsi(close, 14)
            atr = calc_atr(df, 14)
            macd_line, signal_line, hist = calc_macd(close)
            
            # 3. 趋势强度
            adx, plus_di, minus_di = calc_adx(df)
            
            # 4. VWAP (仅日内周期)
            vwap_val = None
            if tf in self.VWAP_VALID_TFS:
                vwap = calc_vwap(df)
                vwap_val = smart_fmt(vwap.iloc[-1])
            
            # 5. 布林带
            bb_up, bb_mid, bb_low, bb_width = calc_bollinger_bands(close)
            
            # 6. 成交量分析
            vol_ma20 = volume.shift(1).rolling(window=20).mean().replace(0, float('nan'))
            vol_ratio = volume / vol_ma20
            
            # 7. VP 分布 (自适应回看长度)
            vp_length = self.VP_LENGTH_MAP.get(tf, 360)
            vp = calculate_vp(df, length=vp_length)
            if not vp:
                vp = {"available": False, "reason": "insufficient history, price range or traded volume"}
            vp.update(window_bars=min(vp_length, len(df)), window_start=str(df['time'].iloc[-min(vp_length, len(df))]),
                      method='OHLCV volume allocation approximation; not holder cost distribution')
            
            # ================= 新增：MACD Hist 动量标注 =================
            hist_prev = float(hist.iloc[-2])
            hist_curr = float(hist.iloc[-1])
            if abs(hist_curr) > abs(hist_prev):
                macd_momentum = "hist扩大"
            elif abs(hist_curr) < abs(hist_prev):
                macd_momentum = "hist收敛"
            else:
                macd_momentum = "hist持平"
            
            # ================= 提取最新值 =================
            curr_close = close.iloc[-1]
            e20_val = ema20.iloc[-1]
            e50_val = ema50.iloc[-1]
            e100_val = ema100.iloc[-1]
            e200_val = ema200.iloc[-1]
            
            adx_val = float(adx.iloc[-1])
            smc = calculate_smc(df, atr_series=atr)
            liquidity_sweep_ifvg = calculate_liquidity_sweep_ifvg(df)
            
            # 序列数据
            def to_list(series):
                raw = series.iloc[-candle_limit:].values.tolist()
                return [smart_fmt(float(x)) for x in raw]

            recent_opens = to_list(df['open'])
            recent_closes = to_list(close)
            recent_highs = to_list(high)
            recent_lows = to_list(low)

            # ================= 构建精简结果 =================
            rsi_val = round(float(rsi.iloc[-1]), 1)
            rsi_result = {"rsi": rsi_val}

            result = {
                "data_quality": quality,
                "price": smart_fmt(curr_close),
                "trend": {
                    "status": "",
                    "strength": "",
                    "adx": round(adx_val, 1),
                    "di_plus": round(float(plus_di.iloc[-1]), 1),
                    "di_minus": round(float(minus_di.iloc[-1]), 1),
                },
                "recent_opens": recent_opens,
                "recent_closes": recent_closes,
                "recent_highs": recent_highs,
                "recent_lows": recent_lows,
                "recent_volumes": to_list(volume),
                "recent_times": df['time'].tail(candle_limit).dt.strftime('%Y-%m-%d %H:%M').tolist(),
                "decision_context": build_agent_indicator_context(df, emas, rsi, atr, hist),

                "rsi_analysis": rsi_result,

                "atr": smart_fmt(atr.iloc[-1]),
                "macd": {
                    "diff": smart_fmt(macd_line.iloc[-1]),
                    "dea": smart_fmt(signal_line.iloc[-1]),
                    "hist": smart_fmt(hist_curr),
                    "momentum": macd_momentum,
                },
                "bollinger": {
                    "up": smart_fmt(bb_up.iloc[-1]),
                    "mid": smart_fmt(bb_mid.iloc[-1]),
                    "low": smart_fmt(bb_low.iloc[-1]),
                    "width": round(float(bb_width.iloc[-1]), 4)
                },

                "ema": {
                    "ema_20": smart_fmt(e20_val),
                    "ema_50": smart_fmt(e50_val),
                    "ema_100": smart_fmt(e100_val),
                    "ema_200": smart_fmt(e200_val)
                },

                "volume_analysis": {
                    "current": smart_fmt(volume.iloc[-1]),
                    "ratio": round(float(vol_ratio.iloc[-1]), 2) if pd.notna(vol_ratio.iloc[-1]) else None,
                    "baseline": "previous 20 closed candles, excluding current",
                    "status": "Unavailable" if pd.isna(vol_ratio.iloc[-1]) else "High" if float(vol_ratio.iloc[-1]) > 1.5 else ("Low" if float(vol_ratio.iloc[-1]) < 0.5 else "Normal")
                },

                "vp": vp,
                "smc": smc,
                "liquidity_sweep_ifvg": liquidity_sweep_ifvg
            }

            # VWAP 仅在日内周期输出
            if vwap_val is not None:
                result["vwap"] = vwap_val
                result["vwap_anchor"] = str(df['time'].iloc[-1].floor('D')) + ' UTC (typical-price approximation)'
            band_range = float(bb_up.iloc[-1] - bb_low.iloc[-1])
            result['bollinger']['percent_b'] = round((float(curr_close) - float(bb_low.iloc[-1])) / band_range, 3) if band_range > 0 else None
            result['bollinger']['width_percentile_120'] = round(float((bb_width.tail(120).dropna() <= bb_width.iloc[-1]).mean()) * 100, 1)
            for span in (20, 50, 100, 200):
                if len(df) < span:
                    result['ema'][f'ema_{span}'] = None
            if len(df) < 27:
                result['trend'] = {'available': False, 'adx': None, 'di_plus': None, 'di_minus': None, 'reason': 'ADX requires 27 closed candles'}
            if len(df) <= 14:
                result['rsi_analysis']['rsi'] = None
            if len(df) < 14:
                result['atr'] = None
            if len(df) < 20:
                result['bollinger'] = {'available': False, 'reason': 'requires 20 closed candles'}
            if len(df) < 35:
                result['macd'] = {'available': False, 'reason': 'insufficient warm-up (<35 closed candles)'}

            logger.debug(f"    ✅ [{tf}] Indicators calculated (price={result['price']}, atr={result['atr']}, momentum={macd_momentum})")
            return result
        except Exception as e:
            logger.error(f"❌ Process TF Error [{tf}]: {e}")
            import traceback
            logger.error(f"Traceback:\n{traceback.format_exc()}")
            return None

    # ==========================================
    # 实盘下单逻辑
    # ==========================================
    def place_real_order(self, symbol, action, order_params, agent_name=None):
        try:
            if not self.exchange.markets:
                from backend.mcp.exchange_runtime import load_catalogue
                load_catalogue(self.exchange, market_type=self.market_type)
            symbol = str(symbol)
            
            # --- 日志：收到指令 ---
            logger.info(f"🔔 [REAL_ORDER] 收到指令: {symbol} | {action} | Params: {order_params}")

            if action == 'CANCEL':
                cancel_id = order_params.get('cancel_order_id')
                if cancel_id:
                    is_spot = (getattr(self, 'market_type', None) == 'spot' or
                               self.exchange.options.get('defaultType') == 'spot')
                    if not is_spot:
                        from backend.utils.order_ownership import assert_owned_perpetual_order
                        ownership = assert_owned_perpetual_order(self, symbol, str(cancel_id),
                                                                getattr(self, 'config_id', None) or agent_name,
                                                                allow_unmanaged=True)
                    else:
                        from backend.utils.spot_execution import assert_owned_spot_order
                        ownership = assert_owned_spot_order(
                            self, symbol, str(cancel_id), getattr(self, 'config_id', None) or agent_name
                        )
                    logger.info(f"🔄 [CANCEL] 正在撤单 ID: {cancel_id} ...")
                    res = self._cancel_real_order_with_fallbacks(cancel_id, symbol, prefer_trigger=
                        ownership.get('trigger', False))
                    return {"status": "cancelled", "response": res}
                else:
                    raise ValueError("CANCEL 指令缺失 cancel_order_id 参数")
                return None

            if action == 'CLOSE':
                raw_close_amount = float(order_params.get('amount', 0))
                raw_close_price = float(order_params.get('entry_price', 0))
                explicit_exit_type = order_params.get('exit_type')
                if explicit_exit_type:
                    raw_close_price = float(order_params.get('trigger_price') or 0) if explicit_exit_type == 'stop_market' else float(order_params.get('price') or 0)
                target_pos_side = order_params.get('pos_side', '').upper()
                logger.info(f"🔍 [CLOSE] 检查持仓... 目标: {target_pos_side} | 量: {raw_close_amount} | 价: {raw_close_price}")
                positions = self.exchange.fetch_positions([symbol])
                orders_executed = []

                for pos in positions:
                    amt = float(pos['contracts']) # 当前持仓数量
                    side = pos['side']            # 'long' or 'short'
                    ticker = self.exchange.fetch_ticker(symbol)
                    current_price = float(ticker['last'])
                    # 过滤方向：如果指定了只平 SHORT，就跳过 LONG
                    current_pos_side_str = 'LONG' if side == 'long' else 'SHORT'
                    if target_pos_side and target_pos_side != current_pos_side_str:
                        continue

                    if amt > 0:
                        if explicit_exit_type:
                            from backend.utils.independent_exits import validate_exit
                            validate_exit(explicit_exit_type, current_pos_side_str, current_price,
                                          order_params.get('price'), order_params.get('trigger_price'))
                        # 确定交易方向：平多=Sell，平空=Buy
                        close_side = 'sell' if side == 'long' else 'buy'
                        
                        # 确定数量：部分平仓 vs 全平
                        contract_size = float(pos.get('contractSize') or 1)
                        requested_contracts = raw_close_amount / contract_size
                        final_amt = requested_contracts if (0 < requested_contracts < amt) else amt
                        formatted_amt = self.exchange.amount_to_precision(symbol, final_amt)

                        is_okx = getattr(self.exchange, 'id', '') == 'okx'
                        hedged = bool(pos.get('hedged', True))
                        if is_okx:
                            params = {'hedged': hedged, 'reduceOnly': True}
                        else:
                            params = {'positionSide': current_pos_side_str if hedged else 'BOTH'}
                            if not hedged:
                                params['reduceOnly'] = True
                        
                        order = None
                        if raw_close_price > 0:
                            formatted_price = self.exchange.price_to_precision(symbol, raw_close_price)
                            is_stop_loss = False

                            if explicit_exit_type:
                                is_stop_loss = explicit_exit_type == 'stop_market'
                            elif side == 'long' and float(formatted_price) < current_price:
                                is_stop_loss = True
                            # 平空(Buy): 价格高于现价 -> 止损
                            elif side == 'short' and float(formatted_price) > current_price:
                                is_stop_loss = True

                            if is_stop_loss:
                                logger.info(f"🛑 [CLOSE-STOP] 检测到止损场景 (现价 {current_price} -> 目标 {formatted_price})")
                                
                                # 方案 A: 止损市价单 (推荐，保证止损触发后立刻跑路)
                                order_type = 'STOP_MARKET' # STOP / STOP_LIMIT
                                params['stopLossPrice' if is_okx else 'stopPrice'] = float(formatted_price)
                                is_full_close_stop = final_amt >= amt
                                if is_full_close_stop and not is_okx and not explicit_exit_type:
                                    params['closePosition'] = True
                                    params.pop('reduceOnly', None)
                                
                                # 注意：STOP_MARKET 通常不需要传 price 参数 (传 None)，但需要 stopPrice
                                order_amount = None if is_full_close_stop and not is_okx and not explicit_exit_type else final_amt
                                order = self.exchange.create_order(symbol, 'market' if is_okx else order_type, close_side, order_amount, None, params=params)

                            else:
                                logger.info(f"💰 [CLOSE-TP] 检测到止盈场景 (现价 {current_price} -> 目标 {formatted_price})")
                                order_type = 'LIMIT'
                                params['timeInForce'] = 'GTC'
                                order = self.exchange.create_order(symbol, order_type, close_side, final_amt, float(formatted_price), params=params)
                        else:
                            # 2. 市价平仓 (Market Close)
                            order_type = 'MARKET'
                            logger.info(f"🚀 [CLOSE-MARKET] 下单: {current_pos_side_str} -> {close_side} {formatted_amt} @ 市价")
                            order = self.exchange.create_order(symbol, order_type, close_side, final_amt, params=params)
                        
                        if order:
                            orders_executed.append(order)

                if orders_executed:
                    logger.info(f"✅ [CLOSE] 平仓指令执行完毕，共 {len(orders_executed)} 个订单")
                    return orders_executed[0] if len(orders_executed) == 1 else {"status": "closed", "orders": orders_executed}
                else:
                    logger.warning(f"⚠️ [CLOSE] 未找到对应方向的持仓或持仓为0，跳过")
                    return {"status": "no_position"}

            if action in ['BUY_LIMIT', 'SELL_LIMIT']:
                side = 'buy' if 'BUY' in action else 'sell'
                
                amount = self.exchange.amount_to_precision(symbol, float(order_params['amount']))
                price = self.exchange.price_to_precision(symbol, float(order_params['entry_price']))
                
                params = {'timeInForce': 'GTC'}
                
                is_spot = (self.exchange.options.get('defaultType') == 'spot')
                if not is_spot:
                    pos_side = 'LONG' if side == 'buy' else 'SHORT'
                    params['positionSide'] = pos_side
                    logger.info(f"🚀 [OPEN-LIMIT] 开仓挂单: {pos_side} {side} {amount} @ {price}")
                else:
                    formatted_amount, formatted_price = float(amount), float(price)
                    original_cost = float(order_params['amount']) * float(order_params['entry_price'])
                    if (not all(math.isfinite(value) and value > 0 for value in (formatted_amount, formatted_price, original_cost))
                            or formatted_amount * formatted_price > original_cost + 1e-8):
                        raise ccxt.InvalidOrder('现货精度调整后金额超过申请预算或数量/价格无效，请按交易所精度重新提交')
                    from backend.utils.spot_execution import validate_spot_buy_limits
                    validate_spot_buy_limits(self.exchange, symbol, formatted_amount, formatted_price)
                    if order_params.get('client_order_id'):
                        params['clientOrderId'] = str(order_params['client_order_id'])
                    logger.info(f"🚀 [SPOT-LIMIT] 现货挂单: {side} {amount} @ {price}")
                
                order = self.exchange.create_order(symbol, 'LIMIT', side, float(amount), float(price), params=params)
                
                logger.info(f"✅ [OPEN-LIMIT] 挂单成功 ID: {order['id']}")
                return order

        except ccxt.InsufficientFunds as e:
            logger.error(f"❌ [ORDER_ERROR] 资金不足: {e}")
            raise e
        except ccxt.NetworkError as e:
            logger.error(f"❌ [ORDER_ERROR] 网络异常: {e}")
            raise e
        except ccxt.ExchangeError as e:
            logger.error(f"❌ [ORDER_ERROR] 交易所API异常: {e}")
            raise e
        except Exception as e:
            logger.error(f"❌ [ORDER_ERROR] 执行异常: {e}")
            raise e
            
    def fetch_recent_trades(self, symbol, limit=20):
        try:
            return self.exchange.fetch_my_trades(symbol, limit=limit)
        except:
            return []
