import { useEffect, useMemo, useState } from 'react';
import { Alert, Button, Card, Empty, Skeleton, Tag, Tooltip } from 'antd';
import { ArrowRightOutlined, ClockCircleOutlined, ReloadOutlined } from '@ant-design/icons';
import { useNavigate } from 'react-router-dom';
import dayjs from 'dayjs';
import EquityCompareChart from '../components/EquityCompareChart';
import SharedNewsPanel from '../components/SharedNewsPanel';
import PolymarketPanel from '../components/PolymarketPanel';
import { AgentStatus } from '../components/AgentRuntimeStatus';
import { useDashboardSnapshot } from '../hooks/useDashboardSnapshot';
import { usePreferences } from '../app/usePreferences';
import { api } from '../lib/api';
import {
  agentDisplayTitle,
  extractSeriesLatestEquity,
  extractSeriesReturnPct,
  findMatchedSeries,
  normalizePositionSummary,
  resolveAgentLatestEquity,
  resolveAgentReturnPct,
} from '../lib/dashboard';
import './DashboardPage.css';

function formatSymbol(symbol) {
  return String(symbol || '').split(':')[0].trim();
}

function modeLabel(mode, zh) {
  if (mode === 'SPOT_DCA') return zh ? '现货' : 'Spot';
  if (mode === 'REAL') return zh ? '实盘' : 'Live';
  if (mode === 'STRATEGY') return zh ? '模拟' : 'Sim';
  return mode || '—';
}

function modeTone(mode) {
  if (mode === 'REAL') return 'is-real';
  if (mode === 'SPOT_DCA') return 'is-spot';
  return 'is-strategy';
}

function formatMoney(value, digits = 2) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—';
  return Number(value).toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function formatSignedMoney(value, digits = 2) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—';
  const num = Number(value);
  return `${num >= 0 ? '+' : ''}${num.toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })}`;
}

function formatQty(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '—';
  return Number(value).toLocaleString(undefined, { maximumFractionDigits: 6 });
}

function sideLabel(side, zh) {
  if (side === 'LONG') return zh ? '多' : 'LONG';
  if (side === 'SHORT') return zh ? '空' : 'SHORT';
  if (side === 'SPOT') return zh ? '现' : 'SPOT';
  return side || '—';
}

function sideTone(side) {
  if (side === 'LONG') return 'is-long';
  if (side === 'SHORT') return 'is-short';
  return 'is-spot';
}

function pnlToneClass(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return 'ds-value-muted';
  if (Number(value) > 0) return 'ds-value-positive';
  if (Number(value) < 0) return 'ds-value-negative';
  return '';
}

function formatObservedAt(unixSeconds, zh) {
  if (unixSeconds === null || unixSeconds === undefined || !Number.isFinite(Number(unixSeconds))) return '';
  const ts = dayjs.unix(Number(unixSeconds));
  if (!ts.isValid()) return '';
  return `${zh ? '最近观测' : 'Last observed'} ${ts.format('MM-DD HH:mm')}`;
}

export default function DashboardPage() {
  const { locale, t } = usePreferences();
  const zh = locale === 'zh';
  const navigate = useNavigate();
  const { dashboard, loading, error, refresh, revision, marketRefresh } = useDashboardSnapshot();
  const [series, setSeries] = useState([]);
  const [compareIds, setCompareIds] = useState([]);
  const [compareLoading, setCompareLoading] = useState(true);
  const [compareError, setCompareError] = useState('');

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    async function load() {
      setCompareLoading(true);
      try {
        const { data } = await api.get('/public/compare', { signal: controller.signal, timeout: 25000 });
        if (active) {
          setSeries(data.series || []);
          setCompareError('');
        }
      } catch (err) {
        if (active) setCompareError(err.message);
      } finally {
        if (active) setCompareLoading(false);
      }
    }
    load();
    return () => {
      active = false;
      controller.abort();
    };
  }, [revision, marketRefresh]);

  const metrics = dashboard?.overview_metrics || {};
  const runs = metrics.runs_24h || {};
  const today = dashboard?.usage_today || {};
  const agents = dashboard?.agent_summaries || [];

  // Aggregate tracked total equity strictly from grouped /api/public/compare series to avoid double-counting shared accounts.
  const equitySummary = useMemo(() => {
    const readySeries = (series || []).filter(
      (item) => item?.data_state === 'ready' || extractSeriesLatestEquity(item) !== null,
    );
    let totalEquity = 0;
    let equityCount = 0;
    let returnSum = 0;
    let returnCount = 0;
    readySeries.forEach((item) => {
      const eq = extractSeriesLatestEquity(item);
      if (eq !== null) {
        totalEquity += eq;
        equityCount += 1;
      }
      const ret = extractSeriesReturnPct(item);
      if (ret !== null) {
        returnSum += ret;
        returnCount += 1;
      }
    });
    return {
      totalEquity: equityCount > 0 ? totalEquity : null,
      equityCount,
      avgReturnPct: returnCount > 0 ? returnSum / returnCount : null,
    };
  }, [series]);

  const todayCostText =
    Object.entries(today.costs_by_currency || {})
      .map(([currency, cost]) => `${currency} ${Number(cost).toFixed(4)}`)
      .join(' · ') || '—';

  const enabledCount = metrics.enabled_count ?? agents.filter((a) => a.enabled !== false).length;
  const totalAgents = metrics.agent_count ?? agents.length;

  return (
    <div className="boxed-page overview-page">
      <div className="page-header">
        <div className="page-header__main">
          <h1 className="page-header__title">{zh ? '数据总览' : 'Overview'}</h1>
          <span
            className={`status-pill ${dashboard?.scheduler_enabled ? 'status-pill--active' : ''}`}
          >
            <span
              className={`signal-dot ${dashboard?.scheduler_enabled ? 'signal-dot--active' : 'signal-dot--muted'}`}
            />
            {zh
              ? dashboard?.scheduler_enabled
                ? '调度运行中'
                : '调度已暂停'
              : dashboard?.scheduler_enabled
                ? 'Scheduler active'
                : 'Scheduler paused'}
          </span>
        </div>

        <div className="page-header__actions">
          <span className="dashboard-updated-time tabular-num">
            <ClockCircleOutlined />
            {dashboard?.generated_at ? dayjs(dashboard.generated_at).format('HH:mm:ss') : '—'}
          </span>
          <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={refresh}>
            {zh ? '刷新' : 'Refresh'}
          </Button>
        </div>
      </div>

      {error && (
        <Alert
          type={dashboard ? 'warning' : 'error'}
          showIcon
          title={error}
          description={dashboard ? (zh ? '保留上次成功的数据。' : 'Showing the last successful snapshot.') : undefined}
        />
      )}

      {/* Layer 1: 4 core KPIs */}
      <section className="kpi-grid" aria-label={zh ? '核心指标' : 'Key metrics'}>
        <div className="kpi-tile">
          <span className="kpi-tile__label">{zh ? '追踪总权益' : 'Tracked Equity'}</span>
          <span className="kpi-tile__value">
            {equitySummary.totalEquity !== null ? `${formatMoney(equitySummary.totalEquity)} USDT` : '—'}
          </span>
          <span className="kpi-tile__meta">
            {equitySummary.avgReturnPct !== null ? (
              <>
                <span>{zh ? `${equitySummary.equityCount} 条曲线` : `${equitySummary.equityCount} series`}</span>
                <span className={pnlToneClass(equitySummary.avgReturnPct)}>
                  {`${equitySummary.avgReturnPct >= 0 ? '+' : ''}${equitySummary.avgReturnPct.toFixed(2)}%`}
                </span>
              </>
            ) : (
              <span>{zh ? '按权益对比曲线去重汇总' : 'Aggregated from equity series'}</span>
            )}
          </span>
        </div>

        <div className="kpi-tile">
          <span className="kpi-tile__label">{zh ? '活跃任务' : 'Active Agents'}</span>
          <span className="kpi-tile__value">
            {enabledCount} / {totalAgents}
          </span>
          <span className="kpi-tile__meta">
            {zh ? `${runs.running || 0} 个运行中` : `${runs.running || 0} running`}
          </span>
        </div>

        <div className="kpi-tile">
          <span className="kpi-tile__label">{zh ? '近 24h 完成' : '24h Completed'}</span>
          <span className="kpi-tile__value">{runs.finished ?? 0}</span>
          <span className="kpi-tile__meta">
            {zh
              ? `${runs.running || 0} 运行中 · ${runs.failed || 0} 失败`
              : `${runs.running || 0} running · ${runs.failed || 0} failed`}
          </span>
        </div>

        <div className="kpi-tile">
          <span className="kpi-tile__label">{zh ? '今日已知费用' : 'Known Cost Today'}</span>
          <span className="kpi-tile__value">{todayCostText}</span>
          <span className="kpi-tile__meta">
            {zh
              ? `${today.unpriced_calls || 0} 次未定价调用`
              : `${today.unpriced_calls || 0} unpriced calls`}
          </span>
        </div>
      </section>

      {/* Layer 2: Agent Positions & Live PnL Cards (above chart for first-screen visibility) */}
      <section aria-label={zh ? '任务持仓与状态' : 'Agents & positions'}>
        <div className="dashboard-section-head">
          <div className="dashboard-section-title">
            <span>{zh ? '任务持仓与盈亏' : 'Agent Positions & PnL'}</span>
            <Tag variant="filled">{agents.length}</Tag>
          </div>
          <Button type="link" size="small" onClick={() => navigate('/agents')}>
            {zh ? '全部工作台' : 'All workbenches'} <ArrowRightOutlined />
          </Button>
        </div>

        <Skeleton active loading={loading && !dashboard} paragraph={{ rows: 3 }}>
          {agents.length ? (
            <div className="dashboard-agent-grid">
              {agents.map((agent) => {
                const matchedSeries = findMatchedSeries(series, agent.config_id);
                const latestEquity = resolveAgentLatestEquity(agent, matchedSeries);
                const returnPct = resolveAgentReturnPct(agent, matchedSeries);
                const pos = normalizePositionSummary(agent);
                const primaryPos = pos.positions[0] || null;
                const extraPositions = pos.status === 'open' ? Math.max(0, (pos.count ?? pos.positions.length) - 1) : 0;
                const observedNote = formatObservedAt(pos.observed_at, zh);
                const paused = agent.enabled === false;
                const title = agentDisplayTitle(agent);

                return (
                  <button
                    type="button"
                    key={agent.config_id}
                    className={`dashboard-agent-card${paused ? ' is-paused' : ''}`}
                    onClick={() => navigate(`/agents?agent=${encodeURIComponent(agent.config_id)}`)}
                  >
                    {/* Row 1: Identity */}
                    <div className="dashboard-agent-row1">
                      <div className="dashboard-agent-identity">
                        <strong className="dashboard-agent-name" title={title}>
                          {title}
                        </strong>
                        <span className={`dashboard-mode-tag ${modeTone(agent.mode)}`}>
                          {modeLabel(agent.mode, zh)}
                        </span>
                      </div>
                      <AgentStatus agent={agent} zh={zh} />
                    </div>

                    {/* Row 2: Live position summary */}
                    {pos.status === 'open' && primaryPos ? (
                      <Tooltip title={observedNote || undefined}>
                        <div className="dashboard-position-strip">
                          <div className="dashboard-position-main">
                            <span className={`dashboard-pos-side ${sideTone(primaryPos.side)}`}>
                              {sideLabel(primaryPos.side, zh)}
                            </span>
                            <span className="dashboard-pos-symbol">
                              {formatSymbol(primaryPos.symbol) || '—'}
                            </span>
                            <span className="dashboard-pos-amount tabular-num">
                              {formatQty(primaryPos.amount)}
                            </span>
                            {extraPositions > 0 ? (
                              <span className="dashboard-pos-extra tabular-num">+{extraPositions}</span>
                            ) : null}
                          </div>
                          <span className={`dashboard-pos-pnl tabular-num ${pnlToneClass(primaryPos.unrealized_pnl)}`}>
                            {formatSignedMoney(primaryPos.unrealized_pnl)}
                          </span>
                        </div>
                      </Tooltip>
                    ) : pos.status === 'flat' ? (
                      <Tooltip title={observedNote || undefined}>
                        <div className="dashboard-position-strip is-flat">
                          <span>{zh ? '当前空仓' : 'Flat'}</span>
                          {observedNote ? <span className="tabular-num">{dayjs.unix(pos.observed_at).format('HH:mm')}</span> : null}
                        </div>
                      </Tooltip>
                    ) : (
                      <div className="dashboard-position-strip is-unknown">
                        <span>{zh ? '持仓未知' : 'Position unknown'}</span>
                      </div>
                    )}

                    {/* Row 3: 3 numeric KPIs */}
                    <div className="dashboard-agent-kpis">
                      <div>
                        <span>{zh ? '最新权益' : 'Equity'}</span>
                        <strong className="tabular-num">
                          {latestEquity !== null ? formatMoney(latestEquity) : '—'}
                        </strong>
                      </div>
                      <div>
                        <span>{zh ? '区间收益' : 'Return'}</span>
                        <strong className={`tabular-num ${pnlToneClass(returnPct)}`}>
                          {returnPct !== null ? `${returnPct >= 0 ? '+' : ''}${returnPct.toFixed(2)}%` : '—'}
                        </strong>
                      </div>
                      <div>
                        <span>
                          {pos.status === 'open'
                            ? zh
                              ? '持仓浮盈'
                              : 'Unrealized'
                            : zh
                              ? '订单数'
                              : 'Orders'}
                        </span>
                        <strong
                          className={`tabular-num ${pos.status === 'open' ? pnlToneClass(pos.unrealized_pnl) : ''}`}
                        >
                          {pos.status === 'open'
                            ? formatSignedMoney(pos.unrealized_pnl)
                            : (agent.order_total ?? 0)}
                        </strong>
                      </div>
                    </div>

                    {/* Row 4: Footer */}
                    <div className="dashboard-agent-footer">
                      <span className="dashboard-agent-model" title={agent.model || ''}>
                        {agent.model || '—'}
                      </span>
                      <span className="dashboard-agent-meta-right tabular-num">
                        <span>{agent.timestamp || '—'}</span>
                        <ArrowRightOutlined />
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          ) : (
            <Card className="panel-card">
              <Empty description={zh ? '尚未配置交易任务' : 'No agents configured yet'}>
                <Button type="primary" onClick={() => navigate('/settings?tab=tasks')}>
                  {zh ? '前往创建任务' : 'Create an agent'}
                </Button>
              </Empty>
            </Card>
          )}
        </Skeleton>
      </section>

      {/* Layer 3: Equity Compare Chart */}
      <Card
        className="panel-card"
        title={
          <div className="dashboard-section-title">
            <span>{t('equityCompare')}</span>
            {series.length > 0 ? <Tag color="blue">{series.length}</Tag> : null}
          </div>
        }
        loading={compareLoading && !series.length}
      >
        {compareError ? <Alert type="warning" showIcon title={compareError} style={{ marginBottom: 12 }} /> : null}
        <EquityCompareChart series={series} selectedIds={compareIds} onSelectedIdsChange={setCompareIds} />
      </Card>

      {/* Layer 4: Shared News & Collapsed Polymarket */}
      <SharedNewsPanel snapshot={dashboard?.news_snapshot} />

      <details className="content-disclosure dashboard-prediction-disclosure">
        <summary>{zh ? '预测市场观察' : 'Prediction market watch'}</summary>
        <PolymarketPanel />
      </details>
    </div>
  );
}
