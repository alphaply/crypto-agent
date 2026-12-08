"""Order fill notification formatter, deduplicator, and multi-channel dispatcher."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import html
import json
import math
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from backend.app.schemas.notifications import NotificationSettings
from backend.utils.logger import setup_logger

logger = setup_logger("FillNotifications")

TZ_CN = timezone(timedelta(hours=8))
FILL_FRESHNESS_MS = 15 * 60 * 1000
HTTP_TIMEOUT_SECONDS = 8.0

@dataclass
class LLMErrorEvent:
    model: str
    error_type: str
    error_message: str
    error_detail: str = ""
    provider_id: str = ""
    provider_name: str = ""
    config_id: str = ""
    purpose: str = ""
    context: str = ""
    attempts: int = 1
    timestamp_ms: int | None = None


_LLM_ERROR_LABELS: dict[str, str] = {
    "auth_error": "鉴权失败",
    "permission_error": "权限/余额不足",
    "rate_limit": "限流/配额耗尽",
    "timeout": "请求超时",
    "bad_request": "请求被拒",
    "stream_protocol_error": "流响应中断",
    "api_error": "接口服务异常",
    "message_assembly_error": "响应组装失败",
    "persistence_error": "结果落盘失败",
}


_executor: ThreadPoolExecutor | None = None


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    if _executor is None:
        _executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="fill-notify")
    return _executor


@dataclass
class OrderFillEvent:
    delivery_key: str
    config_id: str
    mode: str  # REAL | SPOT_DCA | STRATEGY
    symbol: str
    action: str  # open_long | close_long | open_short | close_short | buy | sell | fill
    price: float | None
    quantity: float | None
    notional: float | None = None
    quote_currency: str = "USDT"
    fee_text: str = ""
    realized_pnl: float | None = None
    timestamp_ms: int | None = None
    order_id: str = ""
    trade_id: str = ""
    reason: str = ""
    task_title: str = ""


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _fmt_num(value: float | None, *, max_decimals: int = 8, min_decimals: int = 0) -> str:
    num = _finite(value)
    if num is None:
        return "—"
    if abs(num) >= 1000:
        formatted = f"{num:,.{min(max_decimals, 4)}f}"
    else:
        formatted = f"{num:.{max_decimals}f}"
    if "." in formatted:
        whole, frac = formatted.split(".", 1)
        frac = frac.rstrip("0")
        if len(frac) < min_decimals:
            frac = frac.ljust(min_decimals, "0")
        formatted = f"{whole}.{frac}" if frac else whole
    return formatted


def _fmt_pnl(value: float | None, currency: str) -> str:
    num = _finite(value)
    if num is None:
        return "—"
    sign = "+" if num > 0 else ""
    return f"{sign}{_fmt_num(num, max_decimals=4, min_decimals=2)} {currency}"


def _fmt_time(timestamp_ms: int | None) -> str:
    ts = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
    return datetime.fromtimestamp(ts / 1000, TZ_CN).strftime("%Y-%m-%d %H:%M:%S")


def _quote_of(symbol: str) -> str:
    if ":" in symbol:
        return symbol.split(":")[-1]
    if "/" in symbol:
        return symbol.split("/")[-1]
    return "USDT"


def _mode_meta(mode: str) -> tuple[str, str]:
    normalized = str(mode or "").upper()
    if normalized == "REAL":
        return "合约", "实盘合约"
    if normalized == "SPOT_DCA":
        return "现货", "现货定投"
    return "模拟", "模拟合约"


def _action_meta(action: str, realized_pnl: float | None) -> tuple[str, str, str]:
    """Return (label, accent_hex, emoji)."""
    key = str(action or "").lower()
    if key == "open_long":
        return "开多", "#16a34a", "🟢"
    if key == "open_short":
        return "开空", "#dc2626", "🔴"
    if key == "close_long":
        emoji = "💰" if (realized_pnl is None or realized_pnl >= 0) else "🔻"
        color = "#16a34a" if (realized_pnl is None or realized_pnl >= 0) else "#dc2626"
        return "平多", color, emoji
    if key == "close_short":
        emoji = "💰" if (realized_pnl is None or realized_pnl >= 0) else "🔻"
        color = "#16a34a" if (realized_pnl is None or realized_pnl >= 0) else "#dc2626"
        return "平空", color, emoji
    if key == "buy":
        return "买入", "#0d9488", "🛒"
    if key == "sell":
        emoji = "💵" if (realized_pnl is None or realized_pnl >= 0) else "🔻"
        color = "#16a34a" if (realized_pnl is None or realized_pnl >= 0) else "#dc2626"
        return "卖出", color, emoji
    return "成交", "#2563eb", "📣"


def format_notification(event: OrderFillEvent) -> dict[str, Any]:
    """Render title, Markdown, HTML card, and structured data for an order fill."""
    quote = event.quote_currency or _quote_of(event.symbol)
    short_mode, full_mode = _mode_meta(event.mode)
    action_label, accent, emoji = _action_meta(event.action, event.realized_pnl)

    price_str = _fmt_num(event.price, max_decimals=8)
    qty_str = _fmt_num(event.quantity, max_decimals=8)
    notional_val = event.notional
    if notional_val is None and event.price is not None and event.quantity is not None:
        notional_val = event.price * event.quantity
    notional_str = f"{_fmt_num(notional_val, max_decimals=4, min_decimals=2)} {quote}" if _finite(notional_val) is not None else "—"
    fee_str = event.fee_text.strip() or "—"
    pnl_val = _finite(event.realized_pnl)
    pnl_str = _fmt_pnl(pnl_val, quote) if pnl_val is not None else "—"
    time_str = _fmt_time(event.timestamp_ms)
    task_name = event.task_title.strip() or event.config_id or "默认任务"

    is_exit = str(event.action or "").lower() in {"close_long", "close_short", "sell"}
    if is_exit and pnl_val is not None:
        sign = "+" if pnl_val > 0 else ""
        title = f"{emoji} [{short_mode}{action_label}] {event.symbol} {sign}{_fmt_num(pnl_val, max_decimals=2, min_decimals=2)} {quote} | 均价 {price_str}"
    else:
        title = f"{emoji} [{short_mode}{action_label}] {event.symbol} {qty_str} | 均价 {price_str}"

    rows = [
        ("交易标的", f"`{event.symbol}`"),
        ("所属任务", task_name),
        ("交易模式", full_mode),
        ("操作方向", f"**{action_label}**"),
        ("成交均价", f"**{price_str} {quote}**"),
        ("成交数量", qty_str),
        ("成交金额", notional_str),
        ("手续费", fee_str),
    ]
    if pnl_val is not None:
        rows.append(("已实现盈亏", f"**{pnl_str}**"))
    rows.append(("成交时间", time_str))
    if event.order_id:
        rows.append(("订单编号", f"`{event.order_id}`"))

    md_lines = [
        f"### {title}",
        "",
        "| 项目 | 详情 |",
        "| :--- | :--- |",
    ]
    for label, val in rows:
        md_lines.append(f"| {label} | {val} |")
    if event.reason:
        clean_reason = " ".join(str(event.reason).split())
        if len(clean_reason) > 260:
            clean_reason = clean_reason[:257] + "..."
        md_lines.extend(["", f"> 💡 **策略理由**：{clean_reason}"])
    markdown = "\n".join(md_lines)

    # HTML card for PushPlus (mobile / WeChat friendly inline CSS)
    esc = html.escape
    pnl_banner = ""
    if pnl_val is not None:
        pnl_bg = "#ecfdf5" if pnl_val >= 0 else "#fef2f2"
        pnl_fg = "#15803d" if pnl_val >= 0 else "#b91c1c"
        pnl_banner = (
            f'<div style="margin:12px 0;padding:10px 14px;border-radius:10px;background:{pnl_bg};'
            f'display:flex;justify-content:space-between;align-items:center;">'
            f'<span style="font-size:12px;color:#475569;">已实现盈亏</span>'
            f'<strong style="font-size:17px;color:{pnl_fg};">{esc(pnl_str)}</strong></div>'
        )
    reason_block = ""
    if event.reason:
        clean_reason = " ".join(str(event.reason).split())
        if len(clean_reason) > 260:
            clean_reason = clean_reason[:257] + "..."
        reason_block = (
            f'<div style="margin-top:12px;padding:10px 12px;border-left:3px solid {accent};'
            f'background:#f8fafc;border-radius:6px;font-size:12.5px;color:#334155;line-height:1.55;">'
            f'<strong>策略理由：</strong>{esc(clean_reason)}</div>'
        )

    html_card = (
        '<div style="max-width:560px;margin:0 auto;font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Roboto,sans-serif;'
        'background:#ffffff;border:1px solid #e2e8f0;border-radius:14px;overflow:hidden;color:#0f172a;">'
        f'<div style="height:4px;background:{accent};"></div>'
        '<div style="padding:16px 18px;">'
        '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">'
        f'<strong style="font-size:17px;color:#0f172a;">{esc(event.symbol)}</strong>'
        '<div>'
        f'<span style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;background:#f1f5f9;color:#475569;margin-right:6px;">{esc(full_mode)}</span>'
        f'<span style="display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:600;background:{accent};color:#ffffff;">{esc(action_label)}</span>'
        '</div></div>'
        f'<div style="font-size:12px;color:#64748b;margin-top:4px;">任务：{esc(task_name)}</div>'
        f'{pnl_banner}'
        '<table style="width:100%;border-collapse:collapse;margin-top:12px;font-size:13px;">'
        f'<tr><td style="padding:6px 0;color:#64748b;border-bottom:1px solid #f1f5f9;">成交均价</td><td style="padding:6px 0;text-align:right;font-weight:600;border-bottom:1px solid #f1f5f9;">{esc(price_str)} {esc(quote)}</td></tr>'
        f'<tr><td style="padding:6px 0;color:#64748b;border-bottom:1px solid #f1f5f9;">成交数量</td><td style="padding:6px 0;text-align:right;font-weight:600;border-bottom:1px solid #f1f5f9;">{esc(qty_str)}</td></tr>'
        f'<tr><td style="padding:6px 0;color:#64748b;border-bottom:1px solid #f1f5f9;">成交金额</td><td style="padding:6px 0;text-align:right;border-bottom:1px solid #f1f5f9;">{esc(notional_str)}</td></tr>'
        f'<tr><td style="padding:6px 0;color:#64748b;border-bottom:1px solid #f1f5f9;">手续费</td><td style="padding:6px 0;text-align:right;border-bottom:1px solid #f1f5f9;">{esc(fee_str)}</td></tr>'
        f'<tr><td style="padding:6px 0;color:#64748b;">成交时间</td><td style="padding:6px 0;text-align:right;">{esc(time_str)}</td></tr>'
        '</table>'
        f'{reason_block}'
        + (f'<div style="margin-top:10px;font-size:11px;color:#94a3b8;">订单号：{esc(event.order_id)}</div>' if event.order_id else '')
        + '</div></div>'
    )

    structured = {
        **asdict(event),
        "mode_label": full_mode,
        "action_label": action_label,
        "time_cn": time_str,
        "notional_computed": _finite(notional_val),
    }
    return {
        "title": title,
        "markdown": markdown,
        "html": html_card,
        "data": structured,
    }


def _serverchan_url(sendkey: str) -> str:
    key = sendkey.strip()
    if not key:
        raise ValueError("Server酱 SendKey 未填写")
    if key.startswith("sctp"):
        match = re.match(r"^sctp(\d+)t", key)
        if not match:
            raise ValueError("Server酱³ SendKey 格式无效")
        return f"https://{match.group(1)}.push.ft07.com/send/{key}.send"
    return f"https://sctapi.ftqq.com/{key}.send"


def _llm_error_type_label(error_type: str) -> str:
    key = str(error_type or "").strip().lower()
    return _LLM_ERROR_LABELS.get(key, key or "调用异常")


def build_llm_error_delivery_key(
    model: str,
    provider_id: str = "",
    *,
    timestamp_ms: int | None = None,
) -> str:
    ts = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
    day_cn = datetime.fromtimestamp(ts / 1000, TZ_CN).strftime("%Y-%m-%d")
    model_clean = str(model or "unknown").strip().lower() or "unknown"
    provider_clean = str(provider_id or "").strip().lower()
    model_key = f"{provider_clean}:{model_clean}" if provider_clean else model_clean
    return f"llm_error:{day_cn}:{model_key}"


def format_llm_error_notification(
    event: LLMErrorEvent,
    *,
    task_title: str = "",
    provider_name: str = "",
) -> dict[str, Any]:
    """Render title, Markdown, HTML card, and structured data for an LLM error alert."""
    from backend.utils.log_safety import redact_log_text

    friendly_type = _llm_error_type_label(event.error_type)
    model_display = str(event.model or "unknown").strip() or "unknown"
    provider_display = (provider_name or event.provider_name or event.provider_id or "").strip()
    time_str = _fmt_time(event.timestamp_ms)
    task_display = (task_title or event.config_id or "").strip()
    purpose_display = str(event.purpose or "").strip()

    raw_detail = " ".join(str(event.error_detail or "").split())
    clean_detail = redact_log_text(raw_detail) if raw_detail else ""
    if len(clean_detail) > 300:
        clean_detail = clean_detail[:297] + "..."

    clean_message = redact_log_text(" ".join(str(event.error_message or "").split())) or "模型调用失败"
    clean_context = redact_log_text(" ".join(str(event.context or "").split()))
    if len(clean_context) > 160:
        clean_context = clean_context[:157] + "..."

    title = f"⚠️ [LLM报错] {model_display} | {friendly_type}"
    rows: list[tuple[str, str]] = [("异常模型", f"`{model_display}`")]
    if provider_display:
        rows.append(("服务商", provider_display))
    rows.append(("错误类型", f"**{friendly_type}** (`{event.error_type or 'unknown'}`)"))
    rows.append(("错误说明", clean_message))
    if task_display:
        rows.append(("所属任务", task_display))
    if purpose_display:
        rows.append(("调用场景", purpose_display))
    rows.append(("尝试次数", f"{max(1, int(event.attempts or 1))} 次"))
    rows.append(("触发时间", time_str))

    md_lines = [
        f"### {title}",
        "",
        "| 项目 | 详情 |",
        "| :--- | :--- |",
    ]
    for label, val in rows:
        md_lines.append(f"| {label} | {val} |")
    if clean_detail:
        md_lines.extend(["", f"> ❗ **错误详情**：{clean_detail}"])
    elif clean_context:
        md_lines.extend(["", f"> ℹ️ **上下文**：{clean_context}"])
    md_lines.extend(["", "> 🔔 同一模型每天最多提醒一次，请及时检查 API 余额、配额或密钥配置。"])
    markdown = "\n".join(md_lines)

    esc = html.escape
    detail_text = clean_detail or clean_context
    detail_block = ""
    if detail_text:
        detail_label = "错误详情：" if clean_detail else "上下文："
        detail_block = (
            f'<div style="margin-top:12px;padding:10px 12px;border-left:3px solid #dc2626;'
            f'background:#fef2f2;border-radius:6px;font-size:12.5px;color:#7f1d1d;line-height:1.55;">'
            f'<strong>{detail_label}</strong>{esc(detail_text)}</div>'
        )
    table_rows = []
    if provider_display:
        table_rows.append(("服务商", provider_display))
    table_rows.append(("错误类型", f"{friendly_type} ({event.error_type or 'unknown'})"))
    table_rows.append(("错误说明", clean_message))
    if task_display:
        table_rows.append(("所属任务", task_display))
    if purpose_display:
        table_rows.append(("调用场景", purpose_display))
    table_rows.append(("尝试次数", f"{max(1, int(event.attempts or 1))} 次"))
    table_rows.append(("触发时间", time_str))
    rows_html = "".join(
        f'<tr><td style="padding:6px 0;color:#64748b;border-bottom:1px solid #f1f5f9;">{esc(lbl)}</td>'
        f'<td style="padding:6px 0;text-align:right;font-weight:500;border-bottom:1px solid #f1f5f9;">{esc(val)}</td></tr>'
        for lbl, val in table_rows
    )
    html_card = (
        '<div style="max-width:560px;margin:0 auto;font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Roboto,sans-serif;'
        'background:#ffffff;border:1px solid #fecaca;border-radius:14px;overflow:hidden;color:#0f172a;">'
        '<div style="height:4px;background:#dc2626;"></div>'
        '<div style="padding:16px 18px;">'
        '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">'
        f'<strong style="font-size:16px;color:#0f172a;">{esc(model_display)}</strong>'
        f'<span style="display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:600;background:#dc2626;color:#ffffff;">{esc(friendly_type)}</span>'
        '</div>'
        f'<table style="width:100%;border-collapse:collapse;margin-top:12px;font-size:13px;">{rows_html}</table>'
        f'{detail_block}'
        '<div style="margin-top:12px;font-size:11.5px;color:#64748b;">'
        '同一模型每天最多提醒一次，请及时检查 API 余额、配额或密钥配置。</div>'
        '</div></div>'
    )

    structured = {
        **asdict(event),
        "error_message": clean_message,
        "error_detail": clean_detail,
        "context": clean_context,
        "provider_name": provider_display,
        "task_title": task_display,
        "error_type_label": friendly_type,
        "time_cn": time_str,
    }
    return {
        "title": title,
        "markdown": markdown,
        "html": html_card,
        "data": structured,
    }


def _send_serverchan(sendkey: str, formatted: dict[str, Any]) -> None:
    url = _serverchan_url(sendkey)
    resp = httpx.post(
        url,
        json={"title": formatted["title"], "desp": formatted["markdown"]},
        timeout=HTTP_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    data = resp.json() if resp.content else {}
    if isinstance(data, dict) and data.get("code") not in (None, 0):
        raise RuntimeError(str(data.get("message") or data.get("info") or f"Server酱返回错误码 {data.get('code')}"))


def _send_pushplus(
    token: str,
    formatted: dict[str, Any],
    *,
    template: str = "html",
    topic: str = "",
) -> None:
    clean_token = token.strip()
    if not clean_token:
        raise ValueError("PushPlus Token 未填写")
    tpl = "markdown" if str(template).lower() == "markdown" else "html"
    payload: dict[str, Any] = {
        "token": clean_token,
        "title": formatted["title"],
        "content": formatted["markdown"] if tpl == "markdown" else formatted["html"],
        "template": tpl,
    }
    if topic and topic.strip():
        payload["topic"] = topic.strip()
    resp = httpx.post("https://www.pushplus.plus/send", json=payload, timeout=HTTP_TIMEOUT_SECONDS)
    resp.raise_for_status()
    data = resp.json() if resp.content else {}
    if isinstance(data, dict) and data.get("code") not in (None, 200):
        raise RuntimeError(str(data.get("msg") or f"PushPlus 返回错误码 {data.get('code')}"))


def _send_webhook(
    url: str,
    formatted: dict[str, Any],
    *,
    secret: str = "",
    headers: dict[str, str] | None = None,
    event_type: str = "order_filled",
) -> None:
    clean_url = url.strip()
    parsed = urlsplit(clean_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Webhook 地址必须是有效的 HTTP(S) URL")
    body = {
        "event": event_type,
        "title": formatted["title"],
        "markdown": formatted["markdown"],
        "data": formatted["data"],
    }
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    req_headers: dict[str, str] = {"Content-Type": "application/json; charset=utf-8"}
    for k, v in (headers or {}).items():
        if str(k).strip():
            req_headers[str(k).strip()] = str(v)
    if secret and secret.strip():
        sig = hmac.new(secret.strip().encode("utf-8"), raw, hashlib.sha256).hexdigest()
        req_headers["X-CryptoAgent-Signature"] = f"sha256={sig}"
    resp = httpx.post(clean_url, content=raw, headers=req_headers, timeout=HTTP_TIMEOUT_SECONDS)
    if not (200 <= resp.status_code < 300):
        raise RuntimeError(f"Webhook HTTP {resp.status_code}: {resp.text[:200]}")


def _is_eligible(event: OrderFillEvent, snapshot: dict[str, Any], settings: NotificationSettings, *, now_ms: int) -> tuple[bool, str]:
    if not settings.enabled:
        return False, ""
    agent = next((item for item in snapshot.get("agents") or [] if item.get("config_id") == event.config_id), None)
    task_title = ""
    task_override = None
    if agent:
        task_title = str(agent.get("title") or "").strip() or str(agent.get("symbol") or "").strip() or event.config_id
        task_override = agent.get("notify_on_fill")
    if task_override is False:
        return False, task_title
    if task_override is None:
        mode = str(event.mode or "").upper()
        if mode == "REAL" and not settings.notify_real:
            return False, task_title
        if mode == "SPOT_DCA" and not settings.notify_spot:
            return False, task_title
        if mode == "STRATEGY" and not settings.notify_mock:
            return False, task_title
    if event.timestamp_ms is not None and (now_ms - int(event.timestamp_ms)) > FILL_FRESHNESS_MS:
        return False, task_title
    return True, task_title


def _claim_delivery(delivery_key: str, config_id: str, channel: str) -> bool:
    from backend import database, storage
    channel_key = f"{delivery_key}:{channel}"
    now_iso = datetime.now(timezone.utc).isoformat()
    with database.get_db_conn() as conn:
        if "notification_deliveries" not in storage.table_names(conn):
            return True
        row = conn.execute(
            """INSERT INTO notification_deliveries(delivery_key, config_id, channel, status, error, created_at)
               VALUES (%s, %s, %s, 'sending', NULL, %s)
               ON CONFLICT (delivery_key) DO NOTHING
               RETURNING delivery_key""",
            (channel_key, config_id, channel, now_iso),
        ).fetchone()
        conn.commit()
        return row is not None


def _finish_delivery(delivery_key: str, channel: str, status: str, error: str | None = None) -> None:
    from backend import database, storage
    channel_key = f"{delivery_key}:{channel}"
    with database.get_db_conn() as conn:
        if "notification_deliveries" not in storage.table_names(conn):
            return
        conn.execute(
            "UPDATE notification_deliveries SET status=%s, error=%s WHERE delivery_key=%s",
            (status, (error or "")[:500] or None, channel_key),
        )
        conn.commit()


def _deliver_to_enabled_channels(
    *,
    delivery_key: str,
    config_id: str,
    formatted: dict[str, Any],
    snapshot: dict[str, Any],
    settings: NotificationSettings,
    dedup: bool,
    webhook_event: str,
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    channels: list[tuple[str, Any]] = []

    sc_key = str(snapshot.get("notify_serverchan_sendkey") or "").strip()
    if settings.serverchan_enabled and sc_key:
        channels.append(("serverchan", lambda: _send_serverchan(sc_key, formatted)))

    pp_token = str(snapshot.get("notify_pushplus_token") or "").strip()
    if settings.pushplus_enabled and pp_token:
        channels.append((
            "pushplus",
            lambda: _send_pushplus(
                pp_token,
                formatted,
                template=settings.pushplus_template,
                topic=settings.pushplus_topic,
            ),
        ))

    wh_url = str(snapshot.get("notify_webhook_url") or "").strip()
    if settings.webhook_enabled and wh_url:
        wh_secret = str(snapshot.get("notify_webhook_secret") or "").strip()
        channels.append((
            "webhook",
            lambda: _send_webhook(
                wh_url,
                formatted,
                secret=wh_secret,
                headers=settings.webhook_headers,
                event_type=webhook_event,
            ),
        ))

    for channel, sender in channels:
        if dedup and not _claim_delivery(delivery_key, config_id, channel):
            results[channel] = {"ok": True, "skipped": "duplicate"}
            continue
        try:
            sender()
            if dedup:
                _finish_delivery(delivery_key, channel, "sent")
            results[channel] = {"ok": True, "message": "发送成功"}
        except Exception as exc:
            err = str(exc) or type(exc).__name__
            logger.warning(f"Notification delivery failed channel={channel} key={delivery_key}: {err}")
            if dedup:
                _finish_delivery(delivery_key, channel, "failed", err)
            results[channel] = {"ok": False, "message": err}
    return results


def process_order_fill_notification(
    event: OrderFillEvent,
    *,
    snapshot: dict[str, Any] | None = None,
    now_ms: int | None = None,
    dedup: bool = True,
) -> dict[str, dict[str, Any]]:
    """Synchronously evaluate eligibility, format, deduplicate, and send across enabled channels."""
    if snapshot is None:
        from backend.config_store import load_effective_runtime_snapshot
        snapshot = load_effective_runtime_snapshot()

    settings = NotificationSettings.model_validate(snapshot.get("notifications") or {})
    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    eligible, task_title = _is_eligible(event, snapshot, settings, now_ms=current_ms)
    if not eligible:
        return {}

    if not event.task_title and task_title:
        event = OrderFillEvent(**{**asdict(event), "task_title": task_title})

    formatted = format_notification(event)
    return _deliver_to_enabled_channels(
        delivery_key=event.delivery_key,
        config_id=event.config_id,
        formatted=formatted,
        snapshot=snapshot,
        settings=settings,
        dedup=dedup,
        webhook_event="order_filled",
    )


def dispatch_order_fill_notification(event: OrderFillEvent) -> None:
    """Queue an order fill notification in the background without blocking execution."""
    try:
        _get_executor().submit(process_order_fill_notification, event)
    except Exception as exc:
        logger.warning(f"Failed to enqueue fill notification: {exc}")


def process_llm_error_notification(
    event: LLMErrorEvent,
    *,
    snapshot: dict[str, Any] | None = None,
    dedup: bool = True,
) -> dict[str, dict[str, Any]]:
    """Evaluate eligibility, deduplicate once per model per CN day, and send LLM error alert."""
    model_name = str(event.model or "").strip()
    if not model_name:
        return {}
    if snapshot is None:
        from backend.config_store import load_effective_runtime_snapshot
        snapshot = load_effective_runtime_snapshot()

    settings = NotificationSettings.model_validate(snapshot.get("notifications") or {})
    if not settings.enabled or not settings.notify_llm_error:
        return {}

    provider_name = str(event.provider_name or "").strip()
    if not provider_name and event.provider_id:
        provider = next(
            (item for item in (snapshot.get("llm_providers") or []) if item.get("provider_id") == event.provider_id),
            None,
        )
        if provider:
            provider_name = str(provider.get("name") or "").strip()

    task_title = ""
    if event.config_id:
        agent = next((item for item in (snapshot.get("agents") or []) if item.get("config_id") == event.config_id), None)
        if agent:
            task_title = str(agent.get("title") or "").strip() or str(agent.get("symbol") or "").strip() or event.config_id

    delivery_key = build_llm_error_delivery_key(
        model_name,
        event.provider_id,
        timestamp_ms=event.timestamp_ms,
    )
    formatted = format_llm_error_notification(event, task_title=task_title, provider_name=provider_name)
    return _deliver_to_enabled_channels(
        delivery_key=delivery_key,
        config_id=event.config_id or "llm",
        formatted=formatted,
        snapshot=snapshot,
        settings=settings,
        dedup=dedup,
        webhook_event="llm_error",
    )


def dispatch_llm_error_notification(event: LLMErrorEvent) -> None:
    """Queue an LLM error notification in the background without blocking execution."""
    try:
        _get_executor().submit(process_llm_error_notification, event)
    except Exception as exc:
        logger.warning(f"Failed to enqueue LLM error notification: {exc}")


def send_test_notification(
    channel: str = "all",
    draft_notifications: dict[str, Any] | None = None,
    draft_secrets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send a sample order fill notification synchronously for admin verification."""
    from backend.config_store import load_effective_runtime_snapshot

    snapshot = dict(load_effective_runtime_snapshot())
    saved_settings = dict(snapshot.get("notifications") or {})
    if draft_notifications:
        saved_settings.update(draft_notifications)
    settings = NotificationSettings.model_validate(saved_settings)

    def resolve_secret(field: str) -> str:
        override = (draft_secrets or {}).get(field)
        if isinstance(override, dict):
            if override.get("clear"):
                return ""
            if override.get("value"):
                return str(override["value"]).strip()
        elif isinstance(override, str) and override.strip():
            return override.strip()
        return str(snapshot.get(field) or "").strip()

    sample = OrderFillEvent(
        delivery_key=f"test:{int(time.time() * 1000)}",
        config_id="test-notification",
        mode="REAL",
        symbol="BTC/USDT:USDT",
        action="close_short",
        price=94100.0,
        quantity=0.02,
        notional=1882.0,
        quote_currency="USDT",
        fee_text="0.9410 USDT",
        realized_pnl=28.56,
        timestamp_ms=int(time.time() * 1000),
        order_id="TEST-ORDER-001",
        trade_id="TEST-FILL-001",
        reason="这是一条测试通知：价格触及目标止盈位，系统自动执行平仓并推送成交卡片。",
        task_title="测试任务 (BTC 合约)",
    )
    formatted = format_notification(sample)

    targets = ["serverchan", "pushplus", "webhook"] if channel == "all" else [channel]
    results: dict[str, dict[str, Any]] = {}
    for target in targets:
        try:
            if target == "serverchan":
                _send_serverchan(resolve_secret("notify_serverchan_sendkey"), formatted)
            elif target == "pushplus":
                _send_pushplus(
                    resolve_secret("notify_pushplus_token"),
                    formatted,
                    template=settings.pushplus_template,
                    topic=settings.pushplus_topic,
                )
            elif target == "webhook":
                _send_webhook(
                    resolve_secret("notify_webhook_url"),
                    formatted,
                    secret=resolve_secret("notify_webhook_secret"),
                    headers=settings.webhook_headers,
                )
            else:
                raise ValueError(f"未知推送渠道: {target}")
            results[target] = {"ok": True, "message": "测试通知发送成功"}
        except Exception as exc:
            results[target] = {"ok": False, "message": str(exc) or type(exc).__name__}

    any_ok = any(item["ok"] for item in results.values())
    return {"success": any_ok, "results": results, "preview": {"title": formatted["title"], "markdown": formatted["markdown"]}}
