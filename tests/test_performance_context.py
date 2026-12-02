from backend import storage
from unittest.mock import patch

import pytest

from backend.utils.performance_context import equity_metrics, performance_context
from backend.utils.sentiment_context import ratio_evidence
from backend.utils.market_data import MarketTool
from backend.utils.formatters import format_market_data_to_text


def test_equity_loss_recovery_and_drawdown():
    rows = [{'timestamp': str(i), 'total_equity': value}
            for i, value in enumerate([None, float('nan'), 0, 100, 80, 92])]
    result = equity_metrics(rows)
    assert result['return_pct'] == pytest.approx(-8)
    assert result['drawdown_pct'] == pytest.approx(8)
    assert result['max_drawdown_pct'] == pytest.approx(20)
    assert result['samples'] == 3
    assert not equity_metrics(rows[:4])['available']
    assert equity_metrics(rows + [{'timestamp': '7', 'total_equity': 0}])['return_pct'] == -100


def test_performance_is_strictly_scoped_and_uses_selected_window(monkeypatch):
    from datetime import datetime
    from backend.utils.performance_context import performance_data
    conn = storage.connect()

    None  # Production schema is installed by pg.
    conn.cursor().executemany('INSERT INTO balance_history(id,config_id,symbol,timestamp,total_equity) VALUES (%s, %s, %s, %s, %s)', [
        (1, 'a', 'BTC/USDT', '2026-10-14 00:00:18', 100),
        (2, 'b', 'BTC/USDT', '2026-10-14 01:00:00', 1000),
        (3, 'a', 'ETH/USDT', '2026-10-14 01:00:00', 1),
        (4, 'a', 'BTC/USDT', '2026-10-14 12:00:09', 92),
        (5, 'a', 'BTC/USDT', '2020-01-01', 1000),
    ])
    conn.commit()
    from backend.utils import real_returns
    monkeypatch.setattr(real_returns, 'configured_scope', lambda *args, **kwargs: 'verified-account')
    real_returns._save_page('verified-account', real_returns.timestamp_ms('2026-10-14 00:00:18'),
                           real_returns.timestamp_ms('2026-10-14 13:00:00'), [], 0)
    data = performance_data('a', 'BTC/USDT', 'REAL', now=datetime(2026, 10, 14, 13))
    assert data['equity']['return_pct'] == pytest.approx(-8)
    assert data['equity']['start']['timestamp'] == '2026-10-14 00:00:18'
    assert data['profit']['available'] is False
    assert not performance_data('missing', 'BTC/USDT', 'REAL')['equity']['available']
    assert performance_context('a', 'BTC/USDT', 'SPOT_DCA') == ''
    conn.close()


def test_ratio_freshness_missing_intervals_and_invalid_values():
    now = 1800000000000
    rows = [{'timestamp': now - 600000, 'longShortRatio': '2'},
            {'timestamp': now - 300000, 'longShortRatio': '3'}]
    result = ratio_evidence(list(reversed(rows)), 'longShortRatio', now)
    assert result['change_5m_pct'] == 50
    assert result['available']
    assert not ratio_evidence(rows, 'longShortRatio', now + 1000000)['available']
    assert ratio_evidence(rows[:1], 'longShortRatio', now)['change_5m_pct'] is None
    assert not ratio_evidence([{'timestamp': now, 'longShortRatio': 'nan'}], 'longShortRatio', now)['available']


def test_sentiment_partial_failure_preserves_other_sources():
    from unittest.mock import Mock
    tool = MarketTool.__new__(MarketTool)
    tool.exchange = Mock(id='binanceusdm')
    tool.exchange.market.return_value = {'id': 'BTCUSDT'}
    now = 1800000000000
    tool.exchange.fapiDataGetGlobalLongShortAccountRatio.return_value = [{'timestamp': now, 'longShortRatio': '1.2'}]
    tool.exchange.fapiDataGetTopLongShortPositionRatio.side_effect = RuntimeError('offline')
    tool.exchange.fapiDataGetTopLongShortAccountRatio.return_value = []
    tool.exchange.fapiDataGetTakerlongshortRatio.return_value = [{'timestamp': now, 'buySellRatio': '0.8'}]
    tool.exchange.fapiDataGetOpenInterestHist.return_value = [
        {'timestamp': now - 14_400_000, 'sumOpenInterest': '100'},
        {'timestamp': now - 3_600_000, 'sumOpenInterest': '125'},
        {'timestamp': now, 'sumOpenInterest': '150'},
    ]
    with patch('backend.utils.market_data.time.time', return_value=now / 1000):
        sentiment = tool._fetch_binance_specific_sentiment('BTC/USDT')
    assert sentiment['ls_accounts'] == 1.2
    assert sentiment['ls_ratio'] == 'N/A'
    assert sentiment['taker_buy_sell_ratio'] == .8
    assert sentiment['oi_change']['1h_pct'] == 20.0
    assert sentiment['oi_change']['4h_pct'] == 50.0
    text = format_market_data_to_text({'sentiment': sentiment})
    assert 'Taker buy/sell volume' in text
    assert 'fetch failed' in text
    assert 'OI Δ1h/4h: +20.00% / +50.00%' in text
    assert 'timestamp_ms' not in text


pytestmark = pytest.mark.usefixtures("pg")
