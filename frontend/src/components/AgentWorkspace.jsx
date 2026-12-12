import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Empty,
  Form,
  Grid,
  Input,
  InputNumber,
  Modal,
  Pagination,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd';
import DecisionRunPanel from './DecisionRunPanel';
import DecisionMemoryStatus from './DecisionMemoryStatus';
import MemoryExecutionSnapshot from './MemoryExecutionSnapshot';
import TaskExecutionPanel from './TaskExecutionPanel';
import SpotHoldings from './SpotHoldings';
import PositionHistory from './PositionHistory';
import { AgentQueuePanel } from './AgentRuntimeStatus';
import { currentExecution } from '../lib/agentRuntime';
import MarkdownBlock from '../components/MarkdownBlock';
import KlineChart from '../components/KlineChart';
import { TaskStatistics, TradeCallHistory } from './TaskHistory';
import ExitManagementPanel from '../components/ExitManagementPanel';
import { EditOutlined, ReloadOutlined } from '@ant-design/icons';
import { api } from '../lib/api';
import { chartTimeframeOptions, isChartTimeframe, activityRecordKey } from '../lib/dashboard';
import { exitModeLabel, resolveExitMode, exitQuantityLabel } from '../lib/exitManagement';
import { usePreferences } from '../app/usePreferences';

const { Text, Title } = Typography;
const { TextArea } = Input;
const { useBreakpoint } = Grid;

function memorySaveError(error, locale) {
  if (error.response?.status === 401) {
    return locale === 'zh'
      ? '登录已失效，请重新登录后重试。编辑内容已保留。'
      : 'Your session has expired. Sign in again and retry. Your edits are preserved.';
  }
  return error.message || (locale === 'zh' ? '保存失败，请重试。' : 'Save failed. Please retry.');
}

function FactGrid({ items }) {
  return (
    <div className="dashboard-fact-grid">
      {(items || []).map((item) => (
        <div key={item.label} className="dashboard-fact-item">
          <Text type="secondary">{item.label}</Text>
          <div className="dashboard-fact-value">{item.value ?? '-'}</div>
        </div>
      ))}
    </div>
  );
}

function MobileRecordList({ items, emptyText, renderItem }) {
  if (!items?.length) {
    return <Empty description={emptyText} />;
  }
  return <div className="dashboard-mobile-list">{items.map(renderItem)}</div>;
}

function formatPositionValue(value) {
  if (value === null || value === undefined || value === '') return '-';
  const numeric = Number(value);
  if (!Number.isFinite(numeric) || String(value).trim() === '') return value;
  const abs = Math.abs(numeric);
  if (abs === 0) return '0.00';
  if (abs >= 1) return numeric.toFixed(2);
  const decimals = abs >= 0.01 ? 4 : abs >= 0.0001 ? 6 : 8;
  return numeric.toFixed(decimals).replace(/\.?0+$/, '');
}

function isSpotMode(mode) {
  return String(mode || '').toUpperCase() === 'SPOT_DCA';
}

function getMarginBalance(workspace) {
  const stats = workspace?.position || {};
  if (stats.margin_balance !== null && stats.margin_balance !== undefined) {
    return stats.margin_balance;
  }
  const wallet = Number(stats.balance || 0);
  const unrealized = Number(stats.unrealized_pnl || 0);
  return wallet || unrealized ? wallet + unrealized : null;
}

function CopyNumber({ value }) {
  const { t } = usePreferences();
  if (value === null || value === undefined || value === '') return '-';
  const numeric = Number(value);
  const display = Number.isFinite(numeric) ? String(Number(numeric.toPrecision(12))) : String(value);
  return (
    <button
      type="button"
      className="copy-number"
      onClick={() => {
        navigator.clipboard?.writeText(display);
        message.success(t('copied'));
      }}
    >
      {display}
    </button>
  );
}

function CopyText({ value, className = '' }) {
  const { t } = usePreferences();
  if (value === null || value === undefined || value === '') return '-';
  return (
    <button
      type="button"
      className={`copy-text ${className}`}
      onClick={() => {
        navigator.clipboard?.writeText(String(value));
        message.success(t('copied'));
      }}
    >
      {value}
    </button>
  );
}

function getOrderTagColor(row) {
  const eventType = String(row.event_type || '').toUpperCase();
  const side = String(row.side || '').toUpperCase();
  if (eventType.includes('CANCEL')) return 'default';
  if (eventType === 'SL_HIT') return 'error';
  if (eventType === 'TP_HIT') return 'success';
  if (eventType.includes('CLOSE')) return 'processing';
  if (eventType === 'ENTRY_FILLED' || eventType === 'TRADE_FILL') return 'green';
  if (side.includes('SELL') || side.includes('SHORT')) return 'red';
  if (side.includes('BUY') || side.includes('LONG')) return 'green';
  return 'blue';
}

function ActivityMetric({ label, value, tone = '' }) {
  return (
    <div className={`activity-metric ${tone}`}>
      <Text type="secondary">{label}</Text>
      <div>{value ?? '-'}</div>
    </div>
  );
}

function OrderRecordCard({ row, t }) {
  const tagColor = getOrderTagColor(row);
  const price = row.price ?? row.entry_price;
  const pnl = Number(row.realized_pnl ?? row.pnl ?? 0);
  const hasPnl = Number.isFinite(pnl) && Math.abs(pnl) > 1e-12;
  const idRows = [
    row.order_id ? { label: t('orderId'), value: row.order_id } : null,
    row.parent_order_id && row.parent_order_id !== row.order_id ? { label: 'Parent ID', value: row.parent_order_id } : null,
    row.trade_id ? { label: 'Trade ID', value: row.trade_id } : null,
  ].filter(Boolean);

  return (
    <Card
      key={activityRecordKey(row)}
      size="small"
      className="dashboard-mobile-card order-record-card activity-record-card"
      title={
        <Space size={6} wrap>
          {row.symbol ? <Tag>{row.symbol}</Tag> : null}
          <Tag color={tagColor}>{row.event_label || row.action_label || row.status || '-'}</Tag>
          {row.is_auto ? <Tag color="cyan">AUTO</Tag> : null}
          <Text type="secondary" className="tabular-num" style={{ fontSize: 12 }}>
            {row.timestamp || '-'}
          </Text>
        </Space>
      }
    >
      <div className="activity-metric-grid">
        <ActivityMetric label={t('side')} value={row.direction_label || row.side || '-'} />
        <ActivityMetric label={t('price')} value={<CopyNumber value={price} />} />
        <ActivityMetric label={t('amount')} value={<CopyNumber value={row.amount} />} />
        <ActivityMetric label={t('status')} value={row.status || '-'} />
        <ActivityMetric label="PnL" value={formatPositionValue(pnl)} tone={hasPnl ? (pnl > 0 ? 'positive' : 'negative') : ''} />
        {row.fee !== null && row.fee !== undefined ? (
          <ActivityMetric label="Fee" value={`${formatPositionValue(row.fee)} ${row.fee_currency || ''}`.trim()} />
        ) : null}
      </div>

      {idRows.length ? (
        <div className="activity-id-block">
          {idRows.map((item) => (
            <div className="activity-id-row" key={item.label}>
              <Text type="secondary">{item.label}</Text>
              <CopyText value={item.value} className="activity-id-value" />
            </div>
          ))}
        </div>
      ) : null}

      {row.take_profit || row.stop_loss || row.strategy_note ? (
        <div className="activity-risk-row">
          {row.take_profit ? (
            <Tag color="green">
              TP <CopyNumber value={row.take_profit} />
            </Tag>
          ) : null}
          {row.stop_loss ? (
            <Tag color="red">
              SL <CopyNumber value={row.stop_loss} />
            </Tag>
          ) : null}
          {row.strategy_note ? <Text type="secondary">{row.strategy_note}</Text> : null}
        </div>
      ) : null}

      {row.reason ? (
        <div className="activity-reason">
          <Text type="secondary">{t('reason')}</Text>
          <div>{row.reason}</div>
        </div>
      ) : null}
    </Card>
  );
}

const MOBILE_ORDERS_PER_PAGE = 5;

function OrderHistoryList({ orders, t, isMobile }) {
  const [currentPage, setCurrentPage] = useState(1);

  if (!orders?.length) return <Empty description={t('noData')} />;

  if (isMobile) {
    const totalPages = Math.ceil(orders.length / MOBILE_ORDERS_PER_PAGE);
    const safePage = Math.min(currentPage, totalPages);
    const pageOrders = orders.slice((safePage - 1) * MOBILE_ORDERS_PER_PAGE, safePage * MOBILE_ORDERS_PER_PAGE);
    return (
      <div className="paginated-order-list">
        <div className="paginated-order-cards">
          {pageOrders.map((row) => (
            <OrderRecordCard key={activityRecordKey(row)} row={row} t={t} />
          ))}
        </div>
        {totalPages > 1 ? (
          <div className="order-pagination">
            <Pagination
              size="small"
              current={safePage}
              total={orders.length}
              pageSize={MOBILE_ORDERS_PER_PAGE}
              onChange={setCurrentPage}
              showSizeChanger={false}
            />
          </div>
        ) : null}
      </div>
    );
  }

  return (
    <Table
      size="small"
      rowKey={activityRecordKey}
      dataSource={orders}
      pagination={{ pageSize: 10, size: 'small', hideOnSinglePage: orders.length <= 10 }}
      scroll={{ x: 820 }}
      expandable={{
        rowExpandable: (row) =>
          Boolean(
            row.order_id ||
              row.parent_order_id ||
              row.trade_id ||
              row.take_profit ||
              row.stop_loss ||
              row.strategy_note ||
              row.reason,
          ),
        expandedRowRender: (row) => {
          const idRows = [
            row.order_id ? { label: t('orderId'), value: row.order_id } : null,
            row.parent_order_id && row.parent_order_id !== row.order_id
              ? { label: 'Parent ID', value: row.parent_order_id }
              : null,
            row.trade_id ? { label: 'Trade ID', value: row.trade_id } : null,
          ].filter(Boolean);
          return (
            <div className="order-expand-detail">
              {idRows.length ? (
                <Space size={16} wrap>
                  {idRows.map((item) => (
                    <span key={item.label}>
                      <Text type="secondary">{item.label}: </Text>
                      <CopyText value={item.value} className="activity-id-value" />
                    </span>
                  ))}
                </Space>
              ) : null}
              {row.take_profit || row.stop_loss || row.strategy_note ? (
                <Space size={8} wrap>
                  {row.take_profit ? (
                    <Tag color="green">
                      TP <CopyNumber value={row.take_profit} />
                    </Tag>
                  ) : null}
                  {row.stop_loss ? (
                    <Tag color="red">
                      SL <CopyNumber value={row.stop_loss} />
                    </Tag>
                  ) : null}
                  {row.strategy_note ? <Text type="secondary">{row.strategy_note}</Text> : null}
                </Space>
              ) : null}
              {row.reason ? (
                <div>
                  <Text type="secondary">{t('reason')}: </Text>
                  <span>{row.reason}</span>
                </div>
              ) : null}
            </div>
          );
        },
      }}
      columns={[
        {
          title: t('time'),
          dataIndex: 'timestamp',
          width: 150,
          render: (val) => <span className="tabular-num">{val || '—'}</span>,
        },
        {
          title: t('symbol'),
          dataIndex: 'symbol',
          width: 120,
          render: (val) => val || '—',
        },
        {
          title: t('status'),
          key: 'event',
          width: 160,
          render: (_, row) => (
            <Space size={4} wrap>
              <Tag color={getOrderTagColor(row)} style={{ marginInlineEnd: 0 }}>
                {row.event_label || row.action_label || row.status || '—'}
              </Tag>
              {row.is_auto ? (
                <Tag color="cyan" style={{ marginInlineEnd: 0 }}>
                  AUTO
                </Tag>
              ) : null}
            </Space>
          ),
        },
        {
          title: t('side'),
          key: 'side',
          width: 90,
          render: (_, row) => row.direction_label || row.side || '—',
        },
        {
          title: t('price'),
          key: 'price',
          align: 'right',
          width: 110,
          render: (_, row) => <CopyNumber value={row.price ?? row.entry_price} />,
        },
        {
          title: t('amount'),
          dataIndex: 'amount',
          align: 'right',
          width: 100,
          render: (val) => <CopyNumber value={val} />,
        },
        {
          title: 'PnL',
          key: 'pnl',
          align: 'right',
          width: 100,
          render: (_, row) => {
            const pnl = Number(row.realized_pnl ?? row.pnl ?? 0);
            const hasPnl = Number.isFinite(pnl) && Math.abs(pnl) > 1e-12;
            const cls = hasPnl ? (pnl > 0 ? 'ds-value-positive' : 'ds-value-negative') : 'ds-value-muted';
            return <span className={`tabular-num ${cls}`}>{formatPositionValue(pnl)}</span>;
          },
        },
        {
          title: 'Fee',
          key: 'fee',
          align: 'right',
          width: 100,
          render: (_, row) =>
            row.fee !== null && row.fee !== undefined ? (
              <span className="tabular-num">{`${formatPositionValue(row.fee)} ${row.fee_currency || ''}`.trim()}</span>
            ) : (
              '—'
            ),
        },
      ]}
    />
  );
}

export function WorkspacePanel({
  compact = false,
  workspace,
  timeframe,
  setTimeframe,
  authenticated,
  onMemorySaved,
  chartLoading = false,
  chartError = false,
  chartSymbol,
  setChartSymbol,
}) {
  const { t, locale } = usePreferences();
  const zh = locale === 'zh';
  const timeframeControlsRef = useRef(null);
  useEffect(() => {
    const controls = timeframeControlsRef.current;
    const selected = controls?.querySelector('[aria-pressed="true"]');
    if (!selected) return;
    const offset = selected.getBoundingClientRect().left - controls.getBoundingClientRect().left;
    if (offset < 0 || offset + selected.offsetWidth > controls.clientWidth) {
      controls.scrollLeft += offset - (controls.clientWidth - selected.offsetWidth) / 2;
    }
  }, [timeframe]);
  const screens = useBreakpoint();
  const isMobile = !screens.md;
  const agent = workspace?.agent;
  const position = workspace?.position || {};
  const positionUnavailable = Boolean(
    position.error ||
      position.position_complete === false ||
      position.sync_status === 'partial' ||
      position.errors?.some((error) => String(error).includes('fetch_positions_failed')),
  );
  const kline = workspace?.kline || {};
  const shortMemories = workspace?.short_memories?.short_memories || [];
  const recentOrders = workspace?.orders?.orders || [];
  const pendingOrders = kline?.pending_orders || [];
  const ordersEmptyText =
    kline?.orders_complete === false
      ? zh
        ? '挂单读取不完整，不能确认无挂单。'
        : 'Order data is incomplete; no-orders status is unconfirmed.'
      : t('noOpenOrders');
  const spotMode = isSpotMode(agent?.mode || position?.mode);
  const spotStats = position?.dca_stats || {};
  const accountState = workspace.sections?.account;
  const chartSymbols = agent?.symbols?.length ? agent.symbols : [agent?.symbol].filter(Boolean);

  const requestedChartSymbol = chartSymbols.includes(chartSymbol) ? chartSymbol : agent?.symbol;
  const displayedChartSymbol = kline.symbol || agent?.symbol;
  const exitMode = position.exit_management?.mode || resolveExitMode({ ...agent, ...position });
  const independentExits = exitMode === 'independent_exits';

  const [activeView, setActiveView] = useState('overview');
  const [historySubView, setHistorySubView] = useState(() => (authenticated ? 'positions' : 'orders'));
  const [historyRevision, setHistoryRevision] = useState(0);
  const [editingMemory, setEditingMemory] = useState(null);
  const [memoryEditText, setMemoryEditText] = useState('');
  const [memorySaving, setMemorySaving] = useState(false);
  const [memoryError, setMemoryError] = useState('');
  const [editingProtection, setEditingProtection] = useState(null);
  const [protectionTp, setProtectionTp] = useState(null);
  const [protectionSl, setProtectionSl] = useState(null);
  const [clearTp, setClearTp] = useState(false);
  const [clearSl, setClearSl] = useState(false);
  const [protectionSaving, setProtectionSaving] = useState(false);

  const effectiveHistoryView = authenticated ? historySubView : 'orders';

  const openProtectionModal = (pos) => {
    setEditingProtection(pos);
    setProtectionTp(pos.take_profit ?? null);
    setProtectionSl(pos.stop_loss ?? null);
    setClearTp(false);
    setClearSl(false);
  };

  const saveProtection = async () => {
    if (!editingProtection) return;
    setProtectionSaving(true);
    try {
      const tpCleared = clearTp;
      const slCleared = clearSl;
      const response = await api.post('/stats/position/protection', {
        config_id: agent.config_id,
        symbol: editingProtection.symbol || agent.symbol,
        side: editingProtection.side,
        stop_loss: slCleared
          ? null
          : protectionSl !== null && protectionSl !== undefined && protectionSl !== ''
            ? Number(protectionSl)
            : null,
        take_profit: tpCleared
          ? null
          : protectionTp !== null && protectionTp !== undefined && protectionTp !== ''
            ? Number(protectionTp)
            : null,
        clear_stop_loss: slCleared,
        clear_take_profit: tpCleared,
        expected_revision: editingProtection.protection_revision,
      });
      if (!response.data.success || response.data.error) {
        throw new Error(response.data.error || `保护尚未生效：${response.data.state}`);
      }
      setEditingProtection(null);
      message.success(response.data.state === 'WAITING' ? '保护计划已保存，等待入场成交' : '保护已核验并生效');
      window.dispatchEvent(new Event('crypto-agent-dashboard-refresh'));
    } catch (err) {
      message.error(err.response?.data?.detail || err.message || 'Failed to update protection');
    } finally {
      setProtectionSaving(false);
    }
  };

  const openMemoryEdit = (memory) => {
    setMemoryError('');
    setEditingMemory(memory);
    setMemoryEditText(memory.market_summary || '');
  };

  const saveMemoryEdit = async () => {
    if (!editingMemory || memorySaving || !authenticated) return;
    setMemorySaving(true);
    setMemoryError('');
    try {
      const saved = {
        config_id: editingMemory.config_id,
        bucket_start: editingMemory.bucket_start,
        market_summary: memoryEditText,
      };
      const { data } = await api.put('/history/short-memories', saved, { timeout: 30000 });
      if (data.success !== true) throw new Error(data.message || 'Memory save was not confirmed');
      onMemorySaved?.(saved);
      setEditingMemory(null);
      message.success(t('saved'));
      window.dispatchEvent(new Event('crypto-agent-dashboard-refresh'));
    } catch (err) {
      setMemoryError(memorySaveError(err, locale));
    } finally {
      setMemorySaving(false);
    }
  };

  const timeframeOptions = chartTimeframeOptions(workspace?.market_timeframes, timeframe);
  const displayedTimeframe = isChartTimeframe(workspace?.timeframe) ? workspace.timeframe : null;
  const changingTimeframe = displayedTimeframe !== timeframe || displayedChartSymbol !== requestedChartSymbol;
  const waitingForChart = chartLoading || (changingTimeframe && !chartError);
  const chartStatus = waitingForChart
    ? zh
      ? `${changingTimeframe ? '正在加载' : '正在更新'} ${requestedChartSymbol || ''} ${timeframe}，当前显示 ${displayedChartSymbol || ''} ${displayedTimeframe || '—'}。`
      : `${changingTimeframe ? 'Loading' : 'Updating'} ${requestedChartSymbol || ''} ${timeframe}; showing ${displayedChartSymbol || ''} ${displayedTimeframe || '—'}.`
    : chartError
      ? zh
        ? `${requestedChartSymbol || ''} ${timeframe} 行情加载失败，保留 ${displayedChartSymbol || ''} ${displayedTimeframe || '—'} 数据。`
        : `Could not load ${requestedChartSymbol || ''} ${timeframe}. Keeping ${displayedChartSymbol || ''} ${displayedTimeframe || '—'} data.`
      : zh
        ? '自动更新 · 记住上次选择'
        : 'Auto refresh · Interval remembered';

  if (!agent) {
    return (
      <Card className="panel-card loading-card">
        <Spin />
      </Card>
    );
  }

  const activePositions = workspace?.position?.positions || workspace?.kline?.positions || [];
  const hasDualPosition = activePositions.length > 1;

  const buildSinglePositionFacts = (pos) => {
    const unrealized = Number(pos.unrealized_pnl ?? 0);
    const roi = Number(pos.roi_pct ?? 0);
    const pnlTone =
      Number.isFinite(unrealized) && Math.abs(unrealized) > 1e-12
        ? unrealized > 0
          ? 'fact-tone-positive'
          : 'fact-tone-negative'
        : '';
    const roiTone =
      Number.isFinite(roi) && Math.abs(roi) > 1e-12 ? (roi > 0 ? 'fact-tone-positive' : 'fact-tone-negative') : '';
    return [
      {
        label: t('side'),
        value: pos.side ? (
          <Tag color={pos.side === 'SHORT' ? 'red' : 'green'} style={{ margin: 0 }}>
            {pos.side}
          </Tag>
        ) : (
          '-'
        ),
      },
      { label: t('entry'), value: <CopyNumber value={pos.entry_price} /> },
      { label: t('mark'), value: <CopyNumber value={pos.mark_price} /> },
      { label: t('qty'), value: <CopyNumber value={pos.qty || pos.amount || pos.contracts} /> },
      { label: t('unrealizedPnl'), value: <span className={pnlTone}>{formatPositionValue(pos.unrealized_pnl ?? 0)}</span> },
      { label: t('roiPct'), value: <span className={roiTone}>{`${formatPositionValue(pos.roi_pct ?? 0)}%`}</span> },
      { label: t('leverage'), value: pos.leverage ? `${pos.leverage}x` : '-' },
      ...(!independentExits
        ? [
            { label: t('takeProfit'), value: pos.take_profit ? <CopyNumber value={pos.take_profit} /> : '-' },
            { label: t('stopLoss'), value: pos.stop_loss ? <CopyNumber value={pos.stop_loss} /> : '-' },
            {
              label: zh ? '保护状态' : 'Protection',
              value: (
                <Tag color={pos.protection_error ? 'red' : pos.protection_state === 'ACTIVE' ? 'green' : 'orange'}>
                  {pos.protection_error
                    ? zh
                      ? '待核验'
                      : 'Unverified'
                    : pos.protection_state || (zh ? '未设置' : 'Not set')}
                </Tag>
              ),
            },
          ]
        : []),
    ];
  };

  const chartPanel = (
    <Card className="panel-card market-chart-card">
      <div className="market-chart-toolbar">
        <div className="market-chart-heading">
          <Title level={5}>{compact ? (zh ? '市场行情' : 'Market') : t('liveWorkspace')}</Title>
          <Text type="secondary">
            {displayedChartSymbol || '—'} · <strong>{displayedTimeframe || '—'}</strong>
          </Text>
        </div>
        <div className="market-chart-controls">
          {spotMode && chartSymbols.length > 1 && setChartSymbol ? (
            <Select
              size="small"
              aria-label={zh ? '图表标的' : 'Chart symbol'}
              value={requestedChartSymbol}
              options={chartSymbols.map((symbol) => ({ value: symbol, label: symbol }))}
              onChange={setChartSymbol}
              style={{ minWidth: 136 }}
            />
          ) : null}
          <div
            ref={timeframeControlsRef}
            className="market-chart-timeframes"
            role="group"
            aria-label={zh ? 'K线周期' : 'Chart interval'}
          >
            {timeframeOptions.map((value) => (
              <button
                key={value}
                type="button"
                className={`market-chart-timeframe${value === timeframe ? ' is-active' : ''}`}
                aria-pressed={value === timeframe}
                onClick={() => setTimeframe(value)}
              >
                {value}
              </button>
            ))}
          </div>
        </div>
      </div>
      {(!compact || waitingForChart || chartError) && (
        <div
          className={`market-chart-status${chartError && !waitingForChart ? ' is-error' : ''}`}
          role="status"
          aria-live="polite"
          aria-atomic="true"
        >
          {waitingForChart ? <Spin size="small" /> : null}
          <span>{chartStatus}</span>
          {chartError && !waitingForChart ? (
            <Button
              type="link"
              size="small"
              icon={<ReloadOutlined />}
              onClick={() => window.dispatchEvent(new Event('crypto-agent-dashboard-refresh'))}
            >
              {zh ? '重试' : 'Retry'}
            </Button>
          ) : null}
        </div>
      )}
      {compact && !(kline.candles?.length || kline.ohlcv?.length) ? (
        <Text type="secondary">
          {waitingForChart ? (zh ? '行情加载中…' : 'Loading market…') : zh ? '暂无可用行情' : 'No market data available'}
        </Text>
      ) : (
        <div className="chart-wrap chart-wrap-large" aria-busy={waitingForChart}>
          <KlineChart
            payload={kline}
            chartKey={`${workspace?.agent?.config_id}:${displayedChartSymbol || ''}:${displayedTimeframe || 'unknown'}`}
            timeframe={displayedTimeframe}
          />
        </div>
      )}
    </Card>
  );

  const positionPanel = (
    <Card className="panel-card">
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        {accountState?.loading ? (
          <Text type="secondary">
            <Spin size="small" /> {zh ? '正在更新账户…' : 'Updating account…'}
          </Text>
        ) : null}
        <div className="position-header-row">
          <Space size={8} wrap>
            <Text strong>{spotMode ? (zh ? '当前持仓' : 'Current holdings') : t('positions')}</Text>
            {!spotMode ? (
              <Tag color={independentExits ? 'blue' : 'default'}>{exitModeLabel(exitMode, locale)}</Tag>
            ) : null}
            {!spotMode && !independentExits && authenticated && activePositions.length === 1 ? (
              <Button size="small" icon={<EditOutlined />} onClick={() => openProtectionModal(activePositions[0])}>
                {t('adjustTpSl')}
              </Button>
            ) : null}
          </Space>
          {!compact || !spotMode ? (
            <div className="position-kpi-strip">
              {spotMode ? (
                <>
                  <div className="position-kpi-item">
                    <span>{t('marketValue')}</span>
                    <strong>{formatPositionValue(spotStats.market_value)}</strong>
                  </div>
                  <div className="position-kpi-item">
                    <span>{t('remainingCost')}</span>
                    <strong>{formatPositionValue(spotStats.remaining_cost ?? spotStats.total_invested)}</strong>
                  </div>
                </>
              ) : (
                <>
                  <div className="position-kpi-item">
                    <span>{t('marginBalance')}</span>
                    <strong>{formatPositionValue(getMarginBalance(workspace))}</strong>
                  </div>
                  <div className="position-kpi-item">
                    <span>{t('walletBalance')}</span>
                    <strong>{formatPositionValue(position.balance)}</strong>
                  </div>
                </>
              )}
            </div>
          ) : null}
        </div>
        {spotMode ? (
          <SpotHoldings
            configId={agent.config_id}
            symbols={chartSymbols}
            stats={spotStats}
            authenticated={authenticated}
          />
        ) : activePositions.length === 0 ? (
          <Text type={positionUnavailable ? 'warning' : 'secondary'}>
            {positionUnavailable
              ? zh
                ? '仓位读取不完整，不能确认空仓。'
                : 'Position data is incomplete; flat exposure is not confirmed.'
              : t('noActivePositions')}
          </Text>
        ) : hasDualPosition ? (
          <div className="dual-position-grid">
            {activePositions.map((pos, idx) => (
              <div
                key={idx}
                className={`position-card-inner ${pos.side === 'SHORT' ? 'position-card-short' : 'position-card-long'}`}
              >
                <div className="position-card-badge">
                  <Space size={8}>
                    <Tag color={pos.side === 'SHORT' ? 'red' : 'green'}>{pos.side}</Tag>
                    {authenticated && !independentExits ? (
                      <Button size="small" icon={<EditOutlined />} onClick={() => openProtectionModal(pos)}>
                        {t('adjustTpSl')}
                      </Button>
                    ) : null}
                  </Space>
                </div>
                <FactGrid items={buildSinglePositionFacts(pos)} />
              </div>
            ))}
          </div>
        ) : (
          <FactGrid items={buildSinglePositionFacts(activePositions[0])} />
        )}
        {!spotMode ? (
          <ExitManagementPanel management={position.exit_management} hideEmpty={compact && activePositions.length === 0} />
        ) : null}
      </Space>

      <Modal
        open={Boolean(editingProtection)}
        title={`${t('adjustTpSl')} - ${editingProtection?.side || ''} (${editingProtection?.symbol || agent?.symbol || ''})`}
        onCancel={() => setEditingProtection(null)}
        onOk={saveProtection}
        confirmLoading={protectionSaving}
        okText={t('save')}
        cancelText={t('cancel')}
        destroyOnHidden
      >
        {editingProtection ? (
          <Space direction="vertical" size="middle" style={{ width: '100%', marginTop: 12 }}>
            <Alert type="info" showIcon title={t('tpSlNotice')} />
            <Text type="secondary">
              {zh
                ? '作用于同方向整个仓位（含后续加仓）。留空保留原值；仅勾选取消才移除保护。'
                : 'Applies to the entire position side. Leave empty to keep current values; check clear to remove.'}
            </Text>
            {editingProtection.protection_error ? (
              <Alert type="error" showIcon title={editingProtection.protection_error} />
            ) : null}
            <Descriptions size="small" column={2} bordered>
              <Descriptions.Item label={t('side')}>
                <Tag color={editingProtection.side === 'SHORT' ? 'red' : 'green'}>{editingProtection.side}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label={t('entry')}>
                {formatPositionValue(editingProtection.entry_price)}
              </Descriptions.Item>
              <Descriptions.Item label={t('mark')}>
                {formatPositionValue(editingProtection.mark_price)}
              </Descriptions.Item>
              <Descriptions.Item label={t('qty')}>
                {formatPositionValue(editingProtection.qty || editingProtection.amount || editingProtection.contracts)}
              </Descriptions.Item>
            </Descriptions>

            <Form layout="vertical">
              <Form.Item label={t('takeProfitPrice')}>
                <Space direction="vertical" style={{ width: '100%' }}>
                  <InputNumber
                    style={{ width: '100%' }}
                    placeholder={t('takeProfitPrice')}
                    value={clearTp ? null : protectionTp}
                    onChange={(val) => setProtectionTp(val)}
                    disabled={clearTp}
                    min={0.00000001}
                  />
                  <Checkbox checked={clearTp} onChange={(e) => setClearTp(e.target.checked)}>
                    {t('clearTp')}
                  </Checkbox>
                </Space>
              </Form.Item>

              <Form.Item label={t('stopLossPrice')}>
                <Space direction="vertical" style={{ width: '100%' }}>
                  <InputNumber
                    style={{ width: '100%' }}
                    placeholder={t('stopLossPrice')}
                    value={clearSl ? null : protectionSl}
                    onChange={(val) => setProtectionSl(val)}
                    disabled={clearSl}
                    min={0.00000001}
                  />
                  <Checkbox checked={clearSl} onChange={(e) => setClearSl(e.target.checked)}>
                    {t('clearSl')}
                  </Checkbox>
                </Space>
              </Form.Item>
            </Form>
          </Space>
        ) : null}
      </Modal>
    </Card>
  );

  const decisionPanel = <DecisionRunPanel agent={agent} />;
  const summaryPanel = (
    <Card className="panel-card" title={zh ? '策略摘要' : 'Strategy summary'}>
      {agent.decision?.summary_status === 'failed' ? (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 10 }}
          title={zh ? '策略摘要失败，以下保留完整原始记录。' : 'Summary failed. The complete source is preserved below.'}
        />
      ) : null}
      {agent.decision?.summary_status === 'skipped' ? (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 10 }}
          title={zh ? '决策未完成，已跳过策略摘要与记忆更新。' : 'Decision incomplete. Summary and memory updates were skipped.'}
        />
      ) : null}
      <MarkdownBlock content={agent.strategy_logic || (zh ? '暂无策略摘要' : 'No strategy summary yet')} />
    </Card>
  );

  const memoryStatus = agent.memory_update?.status;
  const memoryLabels = zh
    ? {
        pending: '本轮记忆等待更新，以下为最近可用记忆。',
        completed: '本轮记忆已更新',
        failed: '本轮记忆更新失败，保留上一版本。',
        partial: '本轮记忆更新未完成，保留上一版本。',
      }
    : {
        pending: 'Memory update pending. Latest available memory is shown below.',
        completed: 'Memory updated for this run',
        failed: 'Memory update failed. Previous version retained.',
        partial: 'Memory update incomplete. Previous version retained.',
      };

  const memoryPanel = (
    <Card
      className="panel-card"
      title={zh ? '短期记忆' : 'Short-term memory'}
      extra={
        shortMemories[0] && authenticated ? (
          <Button
            size="small"
            type="text"
            aria-label={zh ? '编辑短期记忆' : 'Edit short-term memory'}
            icon={<EditOutlined />}
            onClick={() => openMemoryEdit(shortMemories[0])}
          >
            {t('edit')}
          </Button>
        ) : null
      }
    >
      {memoryStatus ? (
        <Alert
          type={memoryStatus === 'completed' ? 'success' : ['failed', 'partial'].includes(memoryStatus) ? 'warning' : 'info'}
          showIcon
          title={memoryLabels[memoryStatus] || memoryStatus}
          description={agent.memory_update?.error || undefined}
          style={{ marginBottom: 12 }}
        />
      ) : null}
      {!memoryStatus && !agent.decision?.legacy && ['failed', 'skipped'].includes(agent.decision?.summary_status) ? (
        <Alert
          type="info"
          showIcon
          title={
            zh
              ? '策略摘要未完成，本轮未更新记忆；以下为最近可用记忆。'
              : 'Summary incomplete; no memory update for this run. Latest available memory is shown below.'
          }
          style={{ marginBottom: 12 }}
        />
      ) : null}
      {shortMemories[0] ? (
        (() => {
          const memory = shortMemories[0];
          return (
            <Space direction="vertical" size={8} style={{ width: '100%' }}>
              <Text type="secondary" className="memory-source-meta tabular-num">
                {memory.window_start || memory.bucket_start} → {memory.window_end || memory.bucket_end} ·{' '}
                {zh ? '更新于 ' : 'Updated '}
                {memory.created_at} · {zh ? '来源 ' : 'Sources '}
                {memory.source_count ?? 0}
                {memory.version ? ` · v${memory.version}` : ''}
              </Text>
              <div className="memory-reading">
                <MarkdownBlock content={memory.market_summary || ''} />
              </div>
              <MemoryExecutionSnapshot
                key={`${memory.config_id}:${memory.bucket_start}`}
                memory={memory}
                authenticated={authenticated}
                locale={locale}
              />
            </Space>
          );
        })()
      ) : (
        <Empty description={t('noData')} />
      )}
      <Modal
        open={Boolean(editingMemory)}
        title={t('shortMemories')}
        onCancel={() => {
          if (!memorySaving) setEditingMemory(null);
        }}
        onOk={saveMemoryEdit}
        confirmLoading={memorySaving}
        okButtonProps={{ disabled: !authenticated }}
        cancelButtonProps={{ disabled: memorySaving }}
        okText={t('save')}
        cancelText={t('cancel')}
        width={640}
      >
        {editingMemory ? (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            {memoryError ? <Alert type="error" showIcon title={memoryError} /> : null}
            <Text type="secondary">
              {editingMemory.window_start || editingMemory.bucket_start} — {editingMemory.window_end || editingMemory.bucket_end}
            </Text>
            <TextArea rows={10} value={memoryEditText} onChange={(e) => setMemoryEditText(e.target.value)} />
          </Space>
        ) : null}
      </Modal>
    </Card>
  );

  const ordersPanel = (
    <Card
      className="panel-card"
      title={`${t('pendingOrders')} · ${displayedChartSymbol || ''}${compact ? ` (${pendingOrders.length})` : ''}`}
    >
      {kline?.orders_complete === false ? (
        <Alert
          type="warning"
          showIcon
          title={
            zh
              ? '部分订单通道不可用，以下只展示已读取的挂单。'
              : 'Some order channels are unavailable. Only retrieved orders are shown.'
          }
          style={{ marginBottom: 12 }}
        />
      ) : null}
      {compact && !pendingOrders.length ? (
        <Text type="secondary">{ordersEmptyText}</Text>
      ) : isMobile ? (
        <MobileRecordList
          items={pendingOrders}
          emptyText={ordersEmptyText}
          renderItem={(row) => (
            <Card
              key={row.order_id || `${row.side}-${row.price}-${row.amount}`}
              size="small"
              className="dashboard-mobile-card"
              title={row.side || '-'}
              extra={<Tag>{row.type || '-'}</Tag>}
            >
              <FactGrid
                items={[
                  { label: t('price'), value: <CopyNumber value={row.price} /> },
                  ...(row.trigger_price > 0 ? [{ label: t('triggerPrice'), value: <CopyNumber value={row.trigger_price} /> }] : []),
                  {
                    label: t('amount'),
                    value: row.quantity_mode === 'all' ? exitQuantityLabel(row, 'amount', locale) : <CopyNumber value={row.amount} />,
                  },
                  ...('remaining' in row ? [{ label: zh ? '剩余数量' : 'Remaining', value: exitQuantityLabel(row, 'remaining', locale) }] : []),
                  ...(row.take_profit ? [{ label: 'TP', value: <CopyNumber value={row.take_profit} /> }] : []),
                  ...(row.stop_loss ? [{ label: 'SL', value: <CopyNumber value={row.stop_loss} /> }] : []),
                  { label: t('status'), value: row.status || 'OPEN' },
                  { label: t('reason'), value: row.reason || '-' },
                  { label: t('orderId'), value: <CopyText value={row.order_id} className="activity-id-value" /> },
                ]}
              />
            </Card>
          )}
        />
      ) : (
        <Table
          size="small"
          rowKey={(row) => row.order_id || `${row.side}-${row.price}-${row.amount}`}
          dataSource={pendingOrders}
          pagination={false}
          scroll={{ x: compact ? 520 : 860 }}
          expandable={
            compact
              ? {
                  expandedRowRender: (row) => (
                    <FactGrid
                      items={[
                        { label: t('reason'), value: row.reason || '—' },
                        { label: t('orderId'), value: <CopyText value={row.order_id} className="activity-id-value" /> },
                      ]}
                    />
                  ),
                  rowExpandable: (row) => Boolean(row.reason || row.order_id),
                }
              : undefined
          }
          locale={{ emptyText: <Empty description={ordersEmptyText} /> }}
          columns={[
            { title: t('side'), dataIndex: 'side' },
            {
              title: t('type'),
              dataIndex: 'type',
              render: (value, row) => (
                <Space size={4} wrap>
                  <Tag>{value || '-'}</Tag>
                  {row.raw_type && row.raw_type !== value ? <Text type="secondary">{row.raw_type}</Text> : null}
                </Space>
              ),
            },
            { title: t('price'), dataIndex: 'price', render: (value) => <CopyNumber value={value} /> },
            ...(!compact || pendingOrders.some((row) => row.trigger_price > 0)
              ? [{ title: t('triggerPrice'), dataIndex: 'trigger_price', render: (value) => (value > 0 ? <CopyNumber value={value} /> : '-') }]
              : []),
            {
              title: t('amount'),
              dataIndex: 'amount',
              render: (value, row) =>
                row.quantity_mode === 'all' ? exitQuantityLabel(row, 'amount', locale) : <CopyNumber value={value} />,
            },
            ...(pendingOrders.some((row) => 'remaining' in row)
              ? [{ title: zh ? '剩余数量' : 'Remaining', render: (_, row) => exitQuantityLabel(row, 'remaining', locale) }]
              : []),
            ...(!compact || pendingOrders.some((row) => row.take_profit)
              ? [{ title: 'TP', dataIndex: 'take_profit', render: (value) => (value ? <CopyNumber value={value} /> : '-') }]
              : []),
            ...(!compact || pendingOrders.some((row) => row.stop_loss)
              ? [{ title: 'SL', dataIndex: 'stop_loss', render: (value) => (value ? <CopyNumber value={value} /> : '-') }]
              : []),
            { title: t('status'), dataIndex: 'status', render: (value) => value || 'OPEN' },
            ...(!compact
              ? [
                  { title: t('reason'), dataIndex: 'reason', width: 220, render: (value) => value || '-' },
                  { title: t('orderId'), dataIndex: 'order_id', render: (value) => <CopyText value={value} className="activity-id-value" /> },
                ]
              : []),
          ]}
        />
      )}
    </Card>
  );

  const recentOrdersPanel = (
    <Card className="panel-card" title={t('recentOrders')}>
      <OrderHistoryList orders={recentOrders} t={t} isMobile={isMobile} />
    </Card>
  );

  if (compact) {
    const execution = currentExecution(agent);
    const urgentExecution = ['RUNNING', 'FAILED', 'INTERRUPTED'].includes(execution?.status);
    const chartState = workspace.sections?.chart;
    const refreshKey = workspace.refreshKey || agent.timestamp;
    const confirmedEmpty =
      !spotMode &&
      !activePositions.length &&
      !pendingOrders.length &&
      Boolean(workspace.position && workspace.kline) &&
      !positionUnavailable &&
      kline.orders_complete !== false &&
      !accountState?.error &&
      !chartState?.error;

    const accountContent = (
      <>
        {accountState?.error ? (
          <Alert
            type="warning"
            showIcon
            title={zh ? '账户更新失败，保留上次数据' : 'Account refresh failed; keeping previous data'}
            description={accountState.error}
          />
        ) : null}
        {!workspace.position && accountState?.loading ? (
          <Card className="panel-card">
            <Text type="secondary">
              <Spin size="small" /> {zh ? '正在加载账户…' : 'Loading account…'}
            </Text>
          </Card>
        ) : null}
        {confirmedEmpty ? (
          <div className="workspace-empty-line">{zh ? '当前空仓 · 无挂单' : 'No positions · No pending orders'}</div>
        ) : (
          <>
            {workspace.position ? positionPanel : null}
            {workspace.kline ? ordersPanel : null}
          </>
        )}
        {authenticated ? <TradeCallHistory pendingOnly compact configId={agent.config_id} refreshKey={refreshKey} /> : null}
      </>
    );

    const historyOptions = [
      ...(authenticated
        ? [
            { value: 'positions', label: zh ? '持仓历史' : 'Positions' },
            { value: 'operations', label: zh ? '操作记录' : 'Operations' },
          ]
        : []),
      { value: 'orders', label: zh ? '订单记录' : 'Orders' },
    ];

    return (
      <div className="agent-workspace-compact">
        <AgentQueuePanel agent={agent} locale={locale} />
        {urgentExecution ? <TaskExecutionPanel execution={execution} locale={locale} /> : null}
        <Tabs
          activeKey={activeView}
          onChange={setActiveView}
          items={[
            {
              key: 'overview',
              label: zh ? '行情与持仓' : 'Market & Positions',
              children: (
                <div className="workbench-hero-grid">
                  <div className="workbench-chart-col">{chartPanel}</div>
                  <div className="workbench-dock-col">{accountContent}</div>
                </div>
              ),
            },
            {
              key: 'decisions',
              label: zh ? '决策与记忆' : 'Decisions & Memory',
              children: (
                <div className="agent-view-stack">
                  {decisionPanel}
                  <div className="agent-strategy-memory-grid">
                    {summaryPanel}
                    {memoryPanel}
                  </div>
                  {shortMemories.length > 1 ? (
                    <details className="content-disclosure surface-card" style={{ padding: '10px 16px' }}>
                      <summary>
                        {zh
                          ? `历史记忆版本 (${shortMemories.length - 1})`
                          : `Previous memory versions (${shortMemories.length - 1})`}
                      </summary>
                      <Space direction="vertical" size={12} style={{ width: '100%' }}>
                        {shortMemories.slice(1).map((memory) => (
                          <details className="content-disclosure" key={memory.id || memory.bucket_start}>
                            <summary>
                              {memory.created_at} · v{memory.version || '—'}
                            </summary>
                            <div className="memory-reading">
                              <MarkdownBlock content={memory.market_summary || ''} />
                            </div>
                            <MemoryExecutionSnapshot
                              memory={memory}
                              authenticated={authenticated}
                              locale={locale}
                            />
                          </details>
                        ))}
                      </Space>
                    </details>
                  ) : null}
                </div>
              ),
            },
            {
              key: 'history',
              label: zh ? '历史与订单' : 'History & Orders',
              children: (
                <div className="agent-view-stack">
                  {historyOptions.length > 1 ? (
                    <div className="workspace-history-bar">
                      <Segmented
                        value={effectiveHistoryView}
                        onChange={setHistorySubView}
                        options={historyOptions}
                      />
                    </div>
                  ) : null}
                  {effectiveHistoryView === 'positions' && authenticated ? (
                    <PositionHistory
                      configId={agent.config_id}
                      refreshKey={`${refreshKey}:${historyRevision}`}
                      onMutate={() => setHistoryRevision((v) => v + 1)}
                    />
                  ) : effectiveHistoryView === 'operations' && authenticated ? (
                    <TradeCallHistory configId={agent.config_id} refreshKey={refreshKey} />
                  ) : (
                    recentOrdersPanel
                  )}
                </div>
              ),
            },
            ...(authenticated
              ? [
                  {
                    key: 'stats',
                    label: zh ? '绩效统计' : 'Statistics',
                    children: (
                      <div className="agent-view-stack">
                        <TaskStatistics
                          configId={agent.config_id}
                          mode={agent.mode}
                          refreshKey={`${refreshKey}:${historyRevision}`}
                        />
                      </div>
                    ),
                  },
                ]
              : []),
          ]}
        />
      </div>
    );
  }

  return (
    <Space direction="vertical" size="large" style={{ width: '100%' }}>
      <AgentQueuePanel agent={agent} locale={locale} />
      {chartPanel}
      {decisionPanel}
      {summaryPanel}
      {positionPanel}
      {authenticated ? (
        <TaskStatistics key={agent.config_id} mode={agent.mode} configId={agent.config_id} refreshKey={agent.timestamp} />
      ) : null}
      {memoryPanel}
      {ordersPanel}
      {recentOrdersPanel}
    </Space>
  );
}

export function ShortMemoryPanel({ dashboard, authenticated, embedded = false }) {
  const { t, locale } = usePreferences();
  const [rows, setRows] = useState([]);
  const requestIdRef = useRef(0);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState({ symbol: '', config_id: 'ALL', limit: 100 });
  const [modalOpen, setModalOpen] = useState(false);
  const [editingRow, setEditingRow] = useState(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [selectedRowKeys, setSelectedRowKeys] = useState([]);
  const [reviewing, setReviewing] = useState(false);
  const [reviewResult, setReviewResult] = useState(null);
  const reviewInFlight = useRef(false);
  const reviewSequence = useRef(0);
  const [form] = Form.useForm();

  useEffect(() => () => {
    ++reviewSequence.current;
  }, []);

  const configOptions = useMemo(
    () => [
      { label: 'ALL', value: 'ALL' },
      ...(dashboard?.agent_summaries || []).map((agent) => ({ label: agent.config_id, value: agent.config_id })),
    ],
    [dashboard],
  );

  const loadRows = async (nextFilter = filter) => {
    const symbol = nextFilter.symbol || dashboard?.current_symbol;
    const requestId = ++requestIdRef.current;
    setLoading(true);
    try {
      const response = await api.get('/public/short-memories', {
        params: {
          symbol: symbol || undefined,
          config_id: nextFilter.config_id || 'ALL',
          limit: nextFilter.limit || 100,
        },
      });
      if (requestId !== requestIdRef.current) return;
      setRows(response.data.short_memories || []);
      setSelectedRowKeys([]);
    } catch (err) {
      if (requestId === requestIdRef.current) message.error(err.message);
    } finally {
      if (requestId === requestIdRef.current) setLoading(false);
    }
  };

  useEffect(() => {
    const next = { ...filter, symbol: dashboard?.current_symbol || '', config_id: 'ALL' };
    const timer = window.setTimeout(() => {
      setFilter(next);
      setRows([]);
      loadRows(next);
    }, 0);
    return () => {
      window.clearTimeout(timer);
      requestIdRef.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboard?.current_symbol]);

  const openEditor = (row) => {
    setSaveError('');
    setEditingRow(row);
    form.setFieldsValue({
      market_summary: row?.market_summary || '',
    });
    setModalOpen(true);
  };

  const saveMemory = async () => {
    if (!editingRow || saving || !authenticated) return;
    setSaving(true);
    setSaveError('');
    try {
      const values = await form.validateFields();
      const saved = {
        config_id: editingRow.config_id,
        bucket_start: editingRow.bucket_start,
        market_summary: values.market_summary || '',
      };
      const { data } = await api.put('/history/short-memories', saved, { timeout: 30000 });
      if (data.success !== true) throw new Error(data.message || 'Memory save was not confirmed');
      ++requestIdRef.current;
      setRows((previous) =>
        previous.map((row) =>
          row.config_id === saved.config_id && row.bucket_start === saved.bucket_start
            ? { ...row, market_summary: saved.market_summary }
            : row,
        ),
      );
      setModalOpen(false);
      message.success(t('saved'));
      window.dispatchEvent(new Event('crypto-agent-dashboard-refresh'));
      await loadRows();
    } catch (err) {
      if (!err.errorFields) setSaveError(memorySaveError(err, locale));
    } finally {
      setSaving(false);
    }
  };

  const deleteShortMemories = async (payload) => {
    await api.delete('/history/short-memories', { data: payload });
    await loadRows();
    window.dispatchEvent(new Event('crypto-agent-dashboard-refresh'));
    message.success(t('deleted'));
  };

  const deleteSelected = async () => {
    const selected = rows.filter((row) => selectedRowKeys.includes(row.id || `${row.bucket_start}-${row.config_id}`));
    if (!selected.length) return;
    await deleteShortMemories({
      buckets: selected.map((row) => ({
        config_id: row.config_id,
        bucket_start: row.bucket_start,
      })),
    });
  };

  const deleteFiltered = async () => {
    const symbol = filter.symbol || dashboard?.current_symbol;
    if (!symbol) return;
    await deleteShortMemories({
      symbol,
      config_id: filter.config_id || 'ALL',
    });
  };

  const rowKey = (row) => row.id || `${row.bucket_start}-${row.config_id}`;

  const reviewMemory = async () => {
    if (!authenticated || filter.config_id === 'ALL' || !filter.config_id || reviewInFlight.current) return;
    const configId = filter.config_id;
    const sequence = ++reviewSequence.current;
    const zh = locale === 'zh';
    reviewInFlight.current = true;
    setReviewing(true);
    setReviewResult(null);
    try {
      const { data } = await api.post('/history/short-memories/generate', { config_id: configId });
      if (sequence !== reviewSequence.current) return;
      const status = data.review_status;
      const result =
        status === 'partial'
          ? {
              type: 'warning',
              title: zh
                ? '规则操作已有回执；记忆整理未完成，旧记忆保留。'
                : 'Rule operations returned receipts, but memory consolidation did not finish. Previous memory was preserved.',
            }
          : status === 'unchanged'
            ? {
                type: 'info',
                title: zh
                  ? '本窗口无新增证据，沿用已有记忆。'
                  : 'No new evidence for this window. Existing memory is retained.',
              }
            : status === 'completed' && data.generated
              ? { type: 'success', title: zh ? '短期动态记忆已更新。' : 'Short-term memory updated.' }
              : {
                  type: 'error',
                  title: zh ? '复盘未完成，未生成新记忆。' : 'Review did not complete; no new memory was generated.',
                };
      setReviewResult({ ...result, configId, error: data.error || '', receipts: data.rule_receipts || [] });
    } catch (err) {
      if (sequence === reviewSequence.current)
        setReviewResult({
          type: 'error',
          title: zh ? '复盘请求失败，以下仍显示已有记忆。' : 'Review request failed. Existing memory is shown below.',
          configId,
          error: err.message,
          receipts: [],
        });
    } finally {
      reviewInFlight.current = false;
      if (sequence === reviewSequence.current) {
        setReviewing(false);
        await loadRows();
      }
    }
  };

  return (
    <Card
      className={embedded ? 'memory-inner-card' : 'panel-card'}
      title={embedded ? null : t('shortMemories')}
      variant={embedded ? 'borderless' : 'outlined'}
    >
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        <Space className="memory-toolbar" wrap>
          <Select
            style={{ minWidth: 180 }}
            disabled={reviewing}
            value={filter.symbol || dashboard?.current_symbol || undefined}
            options={(dashboard?.symbols || []).map((item) => ({ label: item, value: item }))}
            onChange={(value) => {
              const next = { ...filter, symbol: value };
              setFilter(next);
              loadRows(next);
            }}
          />
          <Select
            style={{ minWidth: 220 }}
            disabled={reviewing}
            value={filter.config_id}
            options={configOptions}
            onChange={(value) => {
              const next = { ...filter, config_id: value };
              setFilter(next);
              loadRows(next);
            }}
          />
          <Select
            style={{ minWidth: 120 }}
            value={filter.limit}
            options={[20, 50, 100, 200].map((value) => ({ label: `${value}`, value }))}
            onChange={(value) => {
              const next = { ...filter, limit: value };
              setFilter(next);
              loadRows(next);
            }}
          />
          <Button onClick={() => loadRows()} loading={loading}>
            {t('refresh')}
          </Button>
          {authenticated ? (
            <>
              <Button
                type="primary"
                onClick={reviewMemory}
                loading={reviewing}
                disabled={!filter.config_id || filter.config_id === 'ALL'}
              >
                {locale === 'zh' ? '复盘并整理' : 'Review and consolidate'}
              </Button>
              <Popconfirm title={t('confirmDelete')} onConfirm={deleteSelected} disabled={!selectedRowKeys.length}>
                <Button danger disabled={!selectedRowKeys.length}>
                  {t('deleteSelected')}
                </Button>
              </Popconfirm>
              <Popconfirm title={t('confirmDelete')} onConfirm={deleteFiltered}>
                <Button danger>{t('deleteFiltered')}</Button>
              </Popconfirm>
            </>
          ) : null}
        </Space>
        {authenticated ? (
          <Text type="secondary">
            {locale === 'zh'
              ? '每次运行后结合前 4 小时摘要更新短期记忆，选择任务可手动整理。'
              : 'Memory refreshes after each run using the previous four hours. Select a task to refresh manually.'}
          </Text>
        ) : null}
        {authenticated && filter.config_id && filter.config_id !== 'ALL' ? (
          <DecisionMemoryStatus key={filter.config_id} configId={filter.config_id} refreshKey={rows} locale={locale} />
        ) : null}
        {authenticated && reviewResult ? (
          <Alert
            type={reviewResult.type}
            showIcon
            title={`${reviewResult.configId} · ${reviewResult.title}`}
            description={
              <Space direction="vertical" style={{ width: '100%' }}>
                {reviewResult.error ? <Text>{reviewResult.error}</Text> : null}
                {reviewResult.receipts.length ? (
                  <details>
                    <summary>
                      {locale === 'zh' ? '规则工具回执' : 'Rule tool receipts'} ({reviewResult.receipts.length})
                    </summary>
                    <pre
                      style={{
                        whiteSpace: 'pre-wrap',
                        overflowWrap: 'anywhere',
                        maxHeight: 300,
                        overflow: 'auto',
                        fontSize: 12,
                      }}
                    >
                      {JSON.stringify(reviewResult.receipts, null, 2)}
                    </pre>
                  </details>
                ) : null}
              </Space>
            }
          />
        ) : null}
        <Table
          size="small"
          rowKey={rowKey}
          rowSelection={
            authenticated
              ? {
                  selectedRowKeys,
                  onChange: setSelectedRowKeys,
                }
              : undefined
          }
          dataSource={rows}
          loading={loading}
          scroll={{ x: 1040 }}
          locale={{ emptyText: <Empty description={t('noData')} /> }}
          expandable={{
            expandedRowRender: (row) => (
              <Space direction="vertical" style={{ width: '100%' }}>
                <MarkdownBlock content={row.market_summary || ''} />
                {!!row.source_summary_ids?.length && (
                  <Text type="secondary">
                    {locale === 'zh' ? '来源摘要：' : 'Source summaries: '}
                    {row.source_summary_ids.join(', ')}
                  </Text>
                )}
                <MemoryExecutionSnapshot
                  key={`${row.config_id}:${row.bucket_start}`}
                  memory={row}
                  authenticated={authenticated}
                  locale={locale}
                  onCleared={({ config_id, bucket_start }) =>
                    setRows((current) =>
                      current.map((item) =>
                        item.config_id === config_id && item.bucket_start === bucket_start
                          ? { ...item, position_summary: '' }
                          : item,
                      ),
                    )
                  }
                />
              </Space>
            ),
          }}
          columns={[
            {
              title: locale === 'zh' ? '窗口开始' : 'Window start',
              dataIndex: 'bucket_start',
              width: 170,
              render: (value, row) => row.window_start || value,
            },
            {
              title: t('end'),
              dataIndex: 'bucket_end',
              width: 170,
              responsive: ['lg'],
              render: (value, row) => row.window_end || value,
            },
            {
              title: locale === 'zh' ? '版本' : 'Version',
              dataIndex: 'version',
              width: 80,
              render: (value) => (value ? `v${value}` : '—'),
            },
            { title: t('symbol'), dataIndex: 'symbol', width: 130, responsive: ['md'] },
            {
              title: t('configColumn'),
              dataIndex: 'config_id',
              width: 180,
              render: (value) => <Tag>{value}</Tag>,
            },
            { title: t('sources'), dataIndex: 'source_count', width: 90, responsive: ['lg'] },
            { title: t('created'), dataIndex: 'created_at', width: 170, responsive: ['lg'] },
            authenticated
              ? {
                  title: '',
                  width: 90,
                  render: (_, row) => <Button onClick={() => openEditor(row)}>{t('edit')}</Button>,
                }
              : {},
          ].filter((item) => item.title !== undefined)}
        />
      </Space>
      <Modal
        title={t('shortMemories')}
        open={modalOpen}
        onOk={saveMemory}
        onCancel={() => {
          if (!saving) setModalOpen(false);
        }}
        confirmLoading={saving}
        okButtonProps={{ disabled: !authenticated }}
        cancelButtonProps={{ disabled: saving }}
        width={760}
        okText={t('save')}
      >
        {saveError ? <Alert type="error" showIcon title={saveError} /> : null}
        <Form form={form} layout="vertical">
          <Form.Item label={t('marketDecision')} name="market_summary">
            <TextArea rows={10} />
          </Form.Item>
        </Form>
      </Modal>
    </Card>
  );
}
