import hashlib
import hmac
import json
import time

from backend.utils import notifications


def _sample_event(**overrides):
    base = dict(
        delivery_key="fill:REAL:btc-real:BTC/USDT:USDT:t1",
        config_id="btc-real",
        mode="REAL",
        symbol="BTC/USDT:USDT",
        action="close_short",
        price=94100.0,
        quantity=0.02,
        notional=1882.0,
        quote_currency="USDT",
        fee_text="0.941 USDT",
        realized_pnl=28.56,
        timestamp_ms=int(time.time() * 1000),
        order_id="ORD-1",
        trade_id="t1",
        reason="Reach take profit target",
        task_title="BTC 实盘",
    )
    base.update(overrides)
    return notifications.OrderFillEvent(**base)


def test_format_notification_outputs_clean_markdown_and_html():
    evt = _sample_event()
    rendered = notifications.format_notification(evt)
    assert "[合约平空]" in rendered["title"]
    assert "+28.56 USDT" in rendered["title"]
    assert "94,100" in rendered["title"]
    assert "| 成交均价 |" in rendered["markdown"]
    assert "Reach take profit target" in rendered["markdown"]
    assert "<table" in rendered["html"]
    assert "#16a34a" in rendered["html"]


def test_serverchan_url_supports_turbo_and_sc3():
    assert notifications._serverchan_url("SCT12345abc") == "https://sctapi.ftqq.com/SCT12345abc.send"
    assert notifications._serverchan_url("sctp98765txyz") == "https://98765.push.ft07.com/send/sctp98765txyz.send"


def test_multi_channel_dispatch_and_webhook_signature(monkeypatch):
    calls = []

    class FakeResp:
        def __init__(self, status_code=200, payload=None):
            self.status_code = status_code
            self._payload = payload if payload is not None else {"code": 0}
            self.content = json.dumps(self._payload).encode()
            self.text = json.dumps(self._payload)

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError("http error")

        def json(self):
            return self._payload

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if "pushplus" in url:
            return FakeResp(200, {"code": 200, "msg": "ok"})
        return FakeResp(200, {"code": 0})

    monkeypatch.setattr(notifications.httpx, "post", fake_post)

    now_ms = int(time.time() * 1000)
    snapshot = {
        "notifications": {
            "enabled": True,
            "serverchan_enabled": True,
            "pushplus_enabled": True,
            "pushplus_template": "html",
            "pushplus_topic": "grp1",
            "webhook_enabled": True,
            "webhook_headers": {"X-Custom": "1"},
            "notify_real": True,
            "notify_spot": True,
            "notify_mock": False,
        },
        "notify_serverchan_sendkey": "SCT999key",
        "notify_pushplus_token": "pp-token",
        "notify_webhook_url": "https://example.com/hook",
        "notify_webhook_secret": "my-secret",
        "agents": [{"config_id": "btc-real", "mode": "REAL", "title": "BTC 实盘"}],
    }

    results = notifications.process_order_fill_notification(
        _sample_event(timestamp_ms=now_ms),
        snapshot=snapshot,
        now_ms=now_ms,
        dedup=False,
    )
    assert results["serverchan"]["ok"] is True
    assert results["pushplus"]["ok"] is True
    assert results["webhook"]["ok"] is True
    assert len(calls) == 3

    wh_url, wh_kwargs = calls[2]
    assert wh_url == "https://example.com/hook"
    expected_sig = "sha256=" + hmac.new(b"my-secret", wh_kwargs["content"], hashlib.sha256).hexdigest()
    assert wh_kwargs["headers"]["X-CryptoAgent-Signature"] == expected_sig
    assert wh_kwargs["headers"]["X-Custom"] == "1"


def test_freshness_guard_and_task_override(monkeypatch):
    sent = []
    monkeypatch.setattr(notifications.httpx, "post", lambda *a, **k: sent.append(a))

    now_ms = int(time.time() * 1000)
    snapshot = {
        "notifications": {
            "enabled": True,
            "serverchan_enabled": True,
            "notify_real": True,
            "notify_mock": False,
        },
        "notify_serverchan_sendkey": "SCT999key",
        "agents": [
            {"config_id": "btc-real", "mode": "REAL", "notify_on_fill": False},
            {"config_id": "mock-1", "mode": "STRATEGY", "notify_on_fill": True},
        ],
    }

    # Historical fill > 15 min old -> skipped
    res_old = notifications.process_order_fill_notification(
        _sample_event(config_id="mock-1", mode="STRATEGY", timestamp_ms=now_ms - 20 * 60 * 1000),
        snapshot=snapshot,
        now_ms=now_ms,
        dedup=False,
    )
    assert res_old == {}

    # Task explicitly disabled -> skipped
    res_off = notifications.process_order_fill_notification(
        _sample_event(config_id="btc-real", mode="REAL", timestamp_ms=now_ms),
        snapshot=snapshot,
        now_ms=now_ms,
        dedup=False,
    )
    assert res_off == {}
    assert sent == []
