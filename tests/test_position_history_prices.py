from backend.utils.position_history import build_positions


def test_spot_position_avg_entry_exit_and_remaining_cost():
    events = [
        {
            "event_id": "t1",
            "trade_id": "t1",
            "order_id": "o1",
            "symbol": "BNB/USDT",
            "side": "SPOT",
            "kind": "entry",
            "timestamp_ms": 1_700_000_000_000,
            "sequence": 0,
            "quantity": 1.0,
            "cost": 600.0,
            "price": 600.0,
            "fees": [{"cost": 0.0, "currency": "USDT"}],
            "source": "trade_history",
            "is_fill": True,
        },
        {
            "event_id": "t2",
            "trade_id": "t2",
            "order_id": "o2",
            "symbol": "BNB/USDT",
            "side": "SPOT",
            "kind": "entry",
            "timestamp_ms": 1_700_000_010_000,
            "sequence": 1,
            "quantity": 1.0,
            "cost": 640.0,
            "price": 640.0,
            "fees": [{"cost": 0.0, "currency": "USDT"}],
            "source": "trade_history",
            "is_fill": True,
        },
        {
            "event_id": "t3",
            "trade_id": "t3",
            "order_id": "o3",
            "symbol": "BNB/USDT",
            "side": "SPOT",
            "kind": "exit",
            "timestamp_ms": 1_700_000_020_000,
            "sequence": 2,
            "quantity": 0.5,
            "cost": 350.0,
            "price": 700.0,
            "fees": [{"cost": 0.0, "currency": "USDT"}],
            "source": "trade_history",
            "is_fill": True,
        },
    ]
    rows = build_positions("spot-1", "SPOT_DCA", "SPOT_DCA:spot-1", events, now_ms=1_700_000_050_000)
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "open"
    assert abs(row["remaining_quantity"] - 1.5) < 1e-9
    assert abs(row["remaining_cost"] - 930.0) < 1e-6
    assert abs(row["avg_entry_price"] - 620.0) < 1e-6
    assert abs(row["avg_exit_price"] - 700.0) < 1e-6


def test_spot_position_closed_keeps_weighted_entry_and_exit_avg():
    events = [
        {
            "event_id": "b1",
            "trade_id": "b1",
            "order_id": "o1",
            "symbol": "ETH/USDT",
            "side": "SPOT",
            "kind": "entry",
            "timestamp_ms": 1_700_000_000_000,
            "sequence": 0,
            "quantity": 2.0,
            "cost": 4000.0,
            "price": 2000.0,
            "fees": [{"cost": 0.0, "currency": "USDT"}],
            "source": "trade_history",
            "is_fill": True,
        },
        {
            "event_id": "s1",
            "trade_id": "s1",
            "order_id": "o2",
            "symbol": "ETH/USDT",
            "side": "SPOT",
            "kind": "exit",
            "timestamp_ms": 1_700_000_010_000,
            "sequence": 1,
            "quantity": 1.0,
            "cost": 2200.0,
            "price": 2200.0,
            "fees": [{"cost": 0.0, "currency": "USDT"}],
            "source": "trade_history",
            "is_fill": True,
        },
        {
            "event_id": "s2",
            "trade_id": "s2",
            "order_id": "o3",
            "symbol": "ETH/USDT",
            "side": "SPOT",
            "kind": "exit",
            "timestamp_ms": 1_700_000_020_000,
            "sequence": 2,
            "quantity": 1.0,
            "cost": 2400.0,
            "price": 2400.0,
            "fees": [{"cost": 0.0, "currency": "USDT"}],
            "source": "trade_history",
            "is_fill": True,
        },
    ]
    rows = build_positions("spot-1", "SPOT_DCA", "SPOT_DCA:spot-1", events, now_ms=1_700_000_050_000)
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "closed"
    assert abs(row["remaining_cost"]) < 1e-9
    assert abs(row["avg_entry_price"] - 2000.0) < 1e-6
    assert abs(row["avg_exit_price"] - 2300.0) < 1e-6


def test_contract_position_avg_entry_and_exit_prices():
    events = [
        {
            "event_id": "e1",
            "trade_id": "e1",
            "order_id": "o1",
            "symbol": "BTC/USDT:USDT",
            "side": "SHORT",
            "kind": "entry",
            "timestamp_ms": 1_700_000_000_000,
            "sequence": 0,
            "quantity": 0.001,
            "price": 90000.0,
            "pnl": 0.0,
            "fees": [{"cost": 0.045, "currency": "USDT"}],
            "source": "execution_fills",
            "is_fill": True,
        },
        {
            "event_id": "e2",
            "trade_id": "e2",
            "order_id": "o2",
            "symbol": "BTC/USDT:USDT",
            "side": "SHORT",
            "kind": "entry",
            "timestamp_ms": 1_700_000_010_000,
            "sequence": 1,
            "quantity": 0.001,
            "price": 92000.0,
            "pnl": 0.0,
            "fees": [{"cost": 0.046, "currency": "USDT"}],
            "source": "execution_fills",
            "is_fill": True,
        },
        {
            "event_id": "x1",
            "trade_id": "x1",
            "order_id": "o3",
            "symbol": "BTC/USDT:USDT",
            "side": "SHORT",
            "kind": "exit",
            "timestamp_ms": 1_700_000_020_000,
            "sequence": 2,
            "quantity": 0.002,
            "price": 89500.0,
            "pnl": 3.0,
            "fees": [{"cost": 0.0895, "currency": "USDT"}],
            "source": "execution_fills",
            "is_fill": True,
        },
    ]
    rows = build_positions("real-1", "REAL", "acc", events, now_ms=1_700_000_050_000)
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "closed"
    assert row["remaining_cost"] is None
    assert abs(row["avg_entry_price"] - 91000.0) < 1e-6
    assert abs(row["avg_exit_price"] - 89500.0) < 1e-6
