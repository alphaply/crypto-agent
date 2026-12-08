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


def test_llm_error_notification_formatting_and_redaction(monkeypatch):
    from backend.utils.log_safety import register_log_secrets

    register_log_secrets("sk-very-secret-api-key-999")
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
        return FakeResp(200, {"code": 0})

    monkeypatch.setattr(notifications.httpx, "post", fake_post)

    ts_ms = 1765166400000  # 2025-12-08 12:00:00 +08:00
    evt = notifications.LLMErrorEvent(
        model="gpt-5.4",
        error_type="permission_error",
        error_message="模型上游拒绝了请求（HTTP 403），请检查账户额度、模型权限或网关/WAF 策略。",
        error_detail="Error 403: insufficient_quota for key=sk-very-secret-api-key-999 Authorization: Bearer tok-abcdefg123",
        provider_id="prov-1",
        config_id="btc-real",
        purpose="decision",
        attempts=1,
        timestamp_ms=ts_ms,
    )
    snapshot = {
        "notifications": {
            "enabled": True,
            "serverchan_enabled": True,
            "webhook_enabled": True,
            "notify_llm_error": True,
        },
        "notify_serverchan_sendkey": "SCT999key",
        "notify_webhook_url": "https://example.com/hook",
        "llm_providers": [{"provider_id": "prov-1", "name": "OpenAI 主通道"}],
        "agents": [{"config_id": "btc-real", "title": "BTC 实盘"}],
    }
    res = notifications.process_llm_error_notification(evt, snapshot=snapshot, dedup=False)
    assert res["serverchan"]["ok"] is True
    assert res["webhook"]["ok"] is True
    assert len(calls) == 2

    sc_payload = calls[0][1]["json"]
    assert "[LLM报错] gpt-5.4 | 权限/余额不足" in sc_payload["title"]
    assert "sk-very-secret-api-key-999" not in sc_payload["desp"]
    assert "tok-abcdefg123" not in sc_payload["desp"]
    assert "[redacted]" in sc_payload["desp"]
    assert "OpenAI 主通道" in sc_payload["desp"]
    assert "BTC 实盘" in sc_payload["desp"]

    wh_body = json.loads(calls[1][1]["content"].decode("utf-8"))
    assert wh_body["event"] == "llm_error"
    assert wh_body["data"]["model"] == "gpt-5.4"
    assert "sk-very-secret-api-key-999" not in wh_body["data"]["error_detail"]


def test_llm_error_daily_dedup_per_model(monkeypatch):
    from datetime import datetime

    claimed = set()
    sent = []

    monkeypatch.setattr(
        notifications,
        "_claim_delivery",
        lambda key, cfg, ch: False if (key, ch) in claimed else (claimed.add((key, ch)) or True),
    )
    monkeypatch.setattr(notifications, "_finish_delivery", lambda *a, **k: None)
    monkeypatch.setattr(notifications, "_send_serverchan", lambda key, fmt: sent.append(fmt["title"]))

    snapshot = {
        "notifications": {
            "enabled": True,
            "serverchan_enabled": True,
            "notify_llm_error": True,
        },
        "notify_serverchan_sendkey": "SCT999key",
    }

    day1_morning = int(datetime(2026, 12, 8, 9, 0, tzinfo=notifications.TZ_CN).timestamp() * 1000)
    day1_night = int(datetime(2026, 12, 8, 23, 55, tzinfo=notifications.TZ_CN).timestamp() * 1000)
    day2_morning = int(datetime(2026, 12, 9, 0, 5, tzinfo=notifications.TZ_CN).timestamp() * 1000)

    # Model A first error on day 1 -> sent
    r1 = notifications.process_llm_error_notification(
        notifications.LLMErrorEvent(model="model-a", error_type="rate_limit", error_message="quota", provider_id="p1", timestamp_ms=day1_morning),
        snapshot=snapshot,
        dedup=True,
    )
    # Model A second error same CN day -> deduplicated
    r2 = notifications.process_llm_error_notification(
        notifications.LLMErrorEvent(model="model-a", error_type="rate_limit", error_message="quota", provider_id="p1", timestamp_ms=day1_night),
        snapshot=snapshot,
        dedup=True,
    )
    # Model B first error same CN day -> sent independently
    r3 = notifications.process_llm_error_notification(
        notifications.LLMErrorEvent(model="model-b", error_type="auth_error", error_message="bad key", provider_id="p1", timestamp_ms=day1_night),
        snapshot=snapshot,
        dedup=True,
    )
    # Model A on next CN day -> sent again
    r4 = notifications.process_llm_error_notification(
        notifications.LLMErrorEvent(model="model-a", error_type="rate_limit", error_message="quota", provider_id="p1", timestamp_ms=day2_morning),
        snapshot=snapshot,
        dedup=True,
    )
    # Disabled toggle -> skipped
    r5 = notifications.process_llm_error_notification(
        notifications.LLMErrorEvent(model="model-c", error_type="timeout", error_message="timeout", timestamp_ms=day2_morning),
        snapshot={**snapshot, "notifications": {**snapshot["notifications"], "notify_llm_error": False}},
        dedup=True,
    )

    assert r1["serverchan"] == {"ok": True, "message": "发送成功"}
    assert r2["serverchan"] == {"ok": True, "skipped": "duplicate"}
    assert r3["serverchan"] == {"ok": True, "message": "发送成功"}
    assert r4["serverchan"] == {"ok": True, "message": "发送成功"}
    assert r5 == {}
    assert len(sent) == 3


def test_invoke_with_retry_dispatches_llm_error_notification_after_failure(monkeypatch):
    import pytest
    import httpx
    from backend.agent import call_audit
    from backend.database import agent_runs
    from backend.utils import llm_utils

    dispatched = []
    monkeypatch.setattr(notifications, "dispatch_llm_error_notification", lambda evt: dispatched.append(evt))
    monkeypatch.setattr(llm_utils, "get_llm_max_retries", lambda: 1)
    monkeypatch.setattr(llm_utils.time, "sleep", lambda *_: None)
    monkeypatch.setattr(agent_runs, "start_agent_run", lambda *a, **k: "run-1")
    monkeypatch.setattr(agent_runs, "finish_agent_run", lambda *a, **k: None)

    class _DummyLogger:
        def info(self, *a, **k):
            pass

        def warning(self, *a, **k):
            pass

        def error(self, *a, **k):
            pass

    # 1. Retryable error that succeeds on attempt 2 -> no error notification
    attempts = {"n": 0}

    def op_recovers():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ReadTimeout("temporary timeout")
        return "ok"

    assert llm_utils.invoke_with_retry(
        lambda: call_audit.audited_invoke(
            op_recovers,
            config_id="cfg-1",
            purpose="decision",
            model="model-recover",
            provider_id="prov-a",
            messages=[],
        ),
        logger=_DummyLogger(),
        context="agent model=model-recover",
    ) == "ok"
    assert dispatched == []

    # 2. Retryable error that exhausts retries -> 1 notification with captured model/provider
    def op_always_timeout():
        raise httpx.ReadTimeout("upstream timed out")

    with pytest.raises(llm_utils.LLMInvocationError):
        llm_utils.invoke_with_retry(
            lambda: call_audit.audited_invoke(
                op_always_timeout,
                config_id="cfg-2",
                purpose="decision",
                model="model-fail",
                provider_id="prov-b",
                messages=[],
            ),
            logger=_DummyLogger(),
            context="agent config_id=cfg-2",
        )
    assert len(dispatched) == 1
    assert dispatched[0].model == "model-fail"
    assert dispatched[0].provider_id == "prov-b"
    assert dispatched[0].config_id == "cfg-2"
    assert dispatched[0].purpose == "decision"
    assert dispatched[0].error_type == "timeout"
    assert dispatched[0].attempts == 2


def test_real_fill_late_attribution_dispatches_notifications(monkeypatch):
    from contextlib import contextmanager
    from backend.utils import execution_history_work, execution_ledger

    dispatched = []
    monkeypatch.setattr(notifications, "dispatch_order_fill_notification", lambda evt: dispatched.append(evt))
    monkeypatch.setattr(execution_ledger, "lock_scope", lambda *a, **k: None)
    monkeypatch.setattr(execution_history_work, "request_history", lambda *a, **k: None)

    now_ms = int(time.time() * 1000)
    fill_payload = json.dumps({
        "price": 95000.0,
        "amount": 0.01,
        "base_amount": 0.01,
        "cost": 950.0,
        "position_side": "LONG",
        "realized_pnl": 15.25,
        "fees": [{"cost": 0.4, "currency": "USDT"}],
    })

    class FakeResult:
        def __init__(self, one=None, all_rows=None):
            self._one = one
            self._all = all_rows or []

        def fetchone(self):
            return self._one

        def fetchall(self):
            return self._all

    class FakeConn:
        def __init__(self, *, returning_rows):
            self.returning_rows = returning_rows
            self.committed = False

        def execute(self, sql, params=None):
            if "RETURNING trade_id" in sql:
                return FakeResult(all_rows=self.returning_rows)
            if "RETURNING l.config_id" in sql:
                return FakeResult(all_rows=self.returning_rows)
            if "FROM execution_order_links" in sql:
                return FakeResult(one=None)
            return FakeResult()

        def commit(self):
            self.committed = True

    reg_rows = [{
        "trade_id": "t-child-1",
        "order_id": "ord-child-1",
        "timestamp_ms": now_ms,
        "payload": fill_payload,
    }]

    @contextmanager
    def fake_conn_register():
        yield FakeConn(returning_rows=reg_rows)

    monkeypatch.setattr(execution_ledger, "get_db_conn", fake_conn_register)
    execution_ledger.register_order(
        "scope-1",
        "BTC/USDT:USDT",
        "ord-child-1",
        "btc-real",
        "stop_loss",
        side="LONG",
        reason="Triggered stop loss",
    )
    assert len(dispatched) == 1
    assert dispatched[0].mode == "REAL"
    assert dispatched[0].action == "close_long"
    assert dispatched[0].realized_pnl == 15.25
    assert dispatched[0].reason == "Triggered stop loss"

    # Historical publication must NOT trigger real-time notifications
    token = execution_history_work.historical_publication.set(True)
    try:
        execution_ledger.register_order("scope-1", "BTC/USDT:USDT", "ord-child-1", "btc-real", "stop_loss", side="LONG")
    finally:
        execution_history_work.historical_publication.reset(token)
    assert len(dispatched) == 1

    # reconcile_linked_fills should also dispatch for newly attributed fills
    class DummyLedger:
        scope = "scope-1"
        symbol = "BTC/USDT:USDT"
        index_state = {"complete": True}

    reconcile_rows = [{
        0: "btc-real",
        "config_id": "btc-real",
        "role": "entry",
        "link_payload": json.dumps({"side": "SHORT", "reason": "Open short limit"}),
        "trade_id": "t-entry-2",
        "order_id": "ord-entry-2",
        "timestamp_ms": now_ms,
        "fill_payload": json.dumps({"price": 96000.0, "amount": 0.02, "cost": 1920.0, "position_side": "SHORT"}),
    }]

    @contextmanager
    def fake_conn_reconcile():
        yield FakeConn(returning_rows=reconcile_rows)

    monkeypatch.setattr(execution_ledger, "get_db_conn", fake_conn_reconcile)
    count = execution_ledger.ExecutionLedger.reconcile_linked_fills(DummyLedger())
    assert count == 1
    assert len(dispatched) == 2
    assert dispatched[1].action == "open_short"
    assert dispatched[1].realized_pnl is None
    assert dispatched[1].delivery_key == "fill:REAL:btc-real:BTC/USDT:USDT:t-entry-2"
