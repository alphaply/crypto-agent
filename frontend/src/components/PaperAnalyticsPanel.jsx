import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { init, use as registerCharts } from 'echarts/core';
import { BarChart, LineChart } from 'echarts/charts';
import { AriaComponent, GridComponent, LegendComponent, TooltipComponent } from 'echarts/components';
import { SVGRenderer } from 'echarts/renderers';
import { Alert, Button, Card, Empty, Select, Space, Spin, Table, Tag } from 'antd';
import { LineChartOutlined, ReloadOutlined } from '@ant-design/icons';
import { usePreferences } from '../app/usePreferences';
import { useLatestRequest } from '../hooks/useLatestRequest';
import { api } from '../lib/api';
import { formatPaperAmount } from '../lib/paperDisplay';

registerCharts([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, AriaComponent, SVGRenderer]);

function formatSigned(value, zh, suffix = '') {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  const num = Number(value);
  const formatted = formatPaperAmount(Math.abs(num), zh);
  const prefix = num > 0 ? '+' : num < 0 ? '-' : '';
  return `${prefix}${formatted}${suffix}`;
}

function formatPct(value, zh) {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  const num = Number(value);
  const formatted = Math.abs(num).toLocaleString(zh ? 'zh-CN' : 'en-US', { maximumFractionDigits: 2 });
  return `${num > 0 ? '+' : num < 0 ? '-' : ''}${formatted}%`;
}

function formatTime(ts, zh) {
  if (ts == null) return '—';
  return new Date(ts * 1000).toLocaleString(zh ? 'zh-CN' : 'en-US');
}

function pnlClass(value) {
  if (value == null || !Number.isFinite(Number(value))) return '';
  if (Number(value) > 0) return ' paper-positive';
  if (Number(value) < 0) return ' paper-negative';
  return '';
}

function EChartBox({ option, emptyText, height = 270 }) {
  const { isDark } = usePreferences();
  const hostRef = useRef(null);
  const chartRef = useRef(null);

  useEffect(() => {
    const el = hostRef.current;
    if (!el || !option) {
      chartRef.current?.dispose();
      chartRef.current = null;
      return;
    }
    const chart = chartRef.current || init(el, null, { renderer: 'svg' });
    chartRef.current = chart;
    chart.setOption(option, true);
    const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(() => chart.resize()) : null;
    observer?.observe(el);
    return () => {
      observer?.disconnect();
    };
  }, [option, isDark]);

  useEffect(() => () => {
    chartRef.current?.dispose();
    chartRef.current = null;
  }, []);

  if (!option) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyText} />;
  }
  return <div ref={hostRef} className="paper-analytics-chart" style={{ height }} />;
}

export default function PaperAnalyticsPanel({
  namespace,
  userId,
  revision,
  zh,
  onSelectAccount,
  onClearUserFilter,
}) {
  const { isDark } = usePreferences();
  const [period, setPeriod] = useState('current_cycle');
  const [response, setResponse] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const { begin, cancel } = useLatestRequest();
  const scope = JSON.stringify([namespace, userId, period]);
  const data = response?.scope === scope ? response.value : null;
  const label = (cn, en) => (zh ? cn : en);
  const format = (v) => formatPaperAmount(v, zh);

  const load = useCallback(async () => {
    const signal = begin();
    if (!signal) return;
    setLoading(true);
    try {
      const { data: value } = await api.get('/mcp/paper/analytics', {
        signal,
        params: {
          period,
          ...(namespace ? { namespace } : {}),
          ...(userId ? { user_id: userId } : {}),
        },
      });
      if (!signal.aborted) {
        setResponse({ scope, value });
        setError('');
      }
    } catch (err) {
      if (!signal.aborted) {
        setResponse(null);
        setError(err.message);
      }
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, [namespace, userId, period, scope, begin]);

  useEffect(() => {
    let active = true;
    Promise.resolve().then(() => { if (active) load(); });
    return () => { active = false; cancel(); };
  }, [load, revision, cancel]);

  const colors = useMemo(() => ({
    text: isDark ? '#e6f1ee' : '#16201e',
    muted: isDark ? '#9ab0ab' : '#586966',
    grid: isDark ? 'rgba(255,255,255,0.08)' : 'rgba(15,32,29,0.08)',
    tooltipBg: isDark ? '#16201e' : '#ffffff',
    positive: '#18a974',
    negative: '#e05252',
    accent: '#2f7df6',
    warn: '#d9822b',
    purple: '#8a63d2',
  }), [isDark]);

  const equityOption = useMemo(() => {
    const rows = data?.equity_curve || [];
    if (!rows.length) return null;
    const dates = rows.map((r) => r.date);
    return {
      tooltip: {
        trigger: 'axis',
        backgroundColor: colors.tooltipBg,
        textStyle: { color: colors.text, fontSize: 12 },
      },
      legend: {
        top: 0,
        textStyle: { color: colors.muted, fontSize: 11 },
      },
      grid: { left: 10, right: 12, top: 34, bottom: 8, containLabel: true },
      xAxis: {
        type: 'category',
        data: dates,
        axisLabel: { color: colors.muted, fontSize: 11 },
        axisLine: { lineStyle: { color: colors.grid } },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: colors.muted, fontSize: 11 },
        splitLine: { lineStyle: { color: colors.grid } },
      },
      series: [
        {
          name: label('每日净盈亏(已实现-利息)', 'Daily net PnL'),
          type: 'bar',
          barMaxWidth: 18,
          data: rows.map((r) => ({
            value: Number((r.daily_net_after_interest ?? 0).toFixed(4)),
            itemStyle: { color: (r.daily_net_after_interest ?? 0) >= 0 ? colors.positive : colors.negative },
          })),
        },
        {
          name: label('累计净收益', 'Cumulative net PnL'),
          type: 'line',
          smooth: true,
          symbolSize: 5,
          data: rows.map((r) => Number((r.cumulative_net_after_interest ?? 0).toFixed(4))),
          lineStyle: { width: 2.5, color: colors.accent },
          itemStyle: { color: colors.accent },
        },
        {
          name: label('累计手续费', 'Cumulative fees'),
          type: 'line',
          smooth: true,
          symbol: 'none',
          data: rows.map((r) => Number((r.cumulative_fees ?? 0).toFixed(4))),
          lineStyle: { width: 1.5, type: 'dashed', color: colors.warn },
          itemStyle: { color: colors.warn },
        },
      ],
    };
  }, [data, colors, zh]);

  const activityCallOption = useMemo(() => {
    const callDaily = data?.calls?.daily || [];
    const curveRows = data?.equity_curve || [];
    const dateSet = new Set([...callDaily.map((d) => d.date), ...curveRows.map((d) => d.date)]);
    const dates = Array.from(dateSet).sort();
    if (!dates.length) return null;
    const callByDate = Object.fromEntries(callDaily.map((d) => [d.date, d]));
    const fillByDate = Object.fromEntries(curveRows.map((d) => [d.date, d]));
    return {
      tooltip: {
        trigger: 'axis',
        backgroundColor: colors.tooltipBg,
        textStyle: { color: colors.text, fontSize: 12 },
      },
      legend: {
        top: 0,
        textStyle: { color: colors.muted, fontSize: 11 },
      },
      grid: { left: 10, right: 12, top: 34, bottom: 8, containLabel: true },
      xAxis: {
        type: 'category',
        data: dates,
        axisLabel: { color: colors.muted, fontSize: 11 },
        axisLine: { lineStyle: { color: colors.grid } },
      },
      yAxis: [
        {
          type: 'value',
          name: label('调用', 'Calls'),
          nameTextStyle: { color: colors.muted, fontSize: 11 },
          axisLabel: { color: colors.muted, fontSize: 11 },
          splitLine: { lineStyle: { color: colors.grid } },
        },
        {
          type: 'value',
          name: label('成交', 'Fills'),
          nameTextStyle: { color: colors.muted, fontSize: 11 },
          axisLabel: { color: colors.muted, fontSize: 11 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: label('成功调用', 'OK calls'),
          type: 'bar',
          stack: 'calls',
          barMaxWidth: 16,
          data: dates.map((d) => callByDate[d]?.success ?? 0),
          itemStyle: { color: colors.accent },
        },
        {
          name: label('失败调用', 'Failed calls'),
          type: 'bar',
          stack: 'calls',
          barMaxWidth: 16,
          data: dates.map((d) => callByDate[d]?.error ?? 0),
          itemStyle: { color: colors.negative },
        },
        {
          name: label('每日成交笔数', 'Daily fills'),
          type: 'line',
          yAxisIndex: 1,
          smooth: true,
          symbolSize: 5,
          data: dates.map((d) => fillByDate[d]?.daily_fills ?? 0),
          lineStyle: { width: 2, color: colors.positive },
          itemStyle: { color: colors.positive },
        },
      ],
    };
  }, [data, colors, zh]);

  const symbolOption = useMemo(() => {
    const rows = (data?.symbols || []).slice(0, 10).slice().reverse();
    if (!rows.length) return null;
    return {
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        backgroundColor: colors.tooltipBg,
        textStyle: { color: colors.text, fontSize: 12 },
      },
      legend: {
        top: 0,
        textStyle: { color: colors.muted, fontSize: 11 },
      },
      grid: { left: 10, right: 16, top: 34, bottom: 8, containLabel: true },
      xAxis: {
        type: 'value',
        axisLabel: { color: colors.muted, fontSize: 11 },
        splitLine: { lineStyle: { color: colors.grid } },
      },
      yAxis: {
        type: 'category',
        data: rows.map((r) => `${r.symbol} (${r.market_type === 'swap' ? label('合约', 'Swap') : label('现货', 'Spot')})`),
        axisLabel: { color: colors.muted, fontSize: 11 },
        axisLine: { lineStyle: { color: colors.grid } },
      },
      series: [
        {
          name: label('名义成交额 (USDT)', 'Volume (USDT)'),
          type: 'bar',
          barMaxWidth: 14,
          data: rows.map((r) => Number((r.volume ?? 0).toFixed(2))),
          itemStyle: { color: colors.accent },
        },
        {
          name: label('已实现净盈亏', 'Realized net PnL'),
          type: 'bar',
          barMaxWidth: 14,
          data: rows.map((r) => ({
            value: Number((r.realized_net ?? 0).toFixed(2)),
            itemStyle: { color: (r.realized_net ?? 0) >= 0 ? colors.positive : colors.negative },
          })),
        },
      ],
    };
  }, [data, colors, zh]);

  const current = data?.overview?.current;
  const perf = data?.overview?.performance;
  const activity = data?.activity;
  const calls = data?.calls;

  return (
    <Spin spinning={loading}>
      <div className="paper-analytics-stack">
        {error && <Alert type="error" showIcon title={error} />}

        <div className="paper-analytics-toolbar">
          <div className="paper-analytics-title">
            <LineChartOutlined />
            <div>
              <strong>{label('交易分析与运行监控', 'Trading analytics & usage')}</strong>
              <span>
                {userId
                  ? label(`当前筛选用户：${userId}（${namespace || label('全部命名空间', 'All namespaces')}）`, `Filtered user: ${userId} (${namespace || 'All namespaces'})`)
                  : label(`统计范围：${namespace || label('全部命名空间', 'All namespaces')}`, `Scope: ${namespace || 'All namespaces'}`)}
              </span>
            </div>
            {userId && onClearUserFilter && (
              <Button size="small" onClick={onClearUserFilter}>
                {label('查看全部用户', 'All users')}
              </Button>
            )}
          </div>
          <Space wrap>
            <Select
              aria-label={label('分析周期', 'Analytics period')}
              value={period}
              onChange={setPeriod}
              options={[
                { value: 'current_cycle', label: label('本轮周期', 'Current cycle') },
                { value: '7d', label: label('近 7 天', 'Last 7 days') },
                { value: '30d', label: label('近 30 天', 'Last 30 days') },
                { value: 'all', label: label('全部历史', 'All time') },
              ]}
            />
            <Button icon={<ReloadOutlined />} onClick={load}>{label('刷新', 'Refresh')}</Button>
          </Space>
        </div>

        <div className="paper-metrics">
          <div className="paper-metric paper-metric-primary">
            <div className="paper-metric-title">
              {label('总收益率 / 净盈亏', 'Return % / Net PnL')}
              {current?.return_pct != null && (
                <Tag className={'paper-return-badge' + pnlClass(current.return_pct)} color={current.return_pct >= 0 ? 'green' : 'red'}>
                  {formatPct(current.return_pct, zh)}
                </Tag>
              )}
            </div>
            <div className={'paper-metric-value' + pnlClass(current?.performance_pnl)}>
              {formatSigned(current?.performance_pnl, zh, ' USDT')}
            </div>
            <div className="paper-metric-note">
              {current?.competition_capital != null
                ? label(`有效本金 ${format(current.competition_capital)} USDT · 当前净资产 ${format(current.net_equity)}`, `Capital ${format(current.competition_capital)} USDT · Equity ${format(current.net_equity)}`)
                : label('含当前未实现盈亏，不含借款', 'Includes unrealized PnL, excludes debt')}
            </div>
          </div>

          <div className="paper-metric">
            <div className="paper-metric-title">{label('账户活跃度 & 成交额', 'Activity & volume')}<span>%</span></div>
            <div className="paper-metric-value">
              {activity ? `${format(activity.active_accounts)} / ${format(activity.total_accounts)}` : '—'}
              {activity?.active_rate_pct != null && (
                <small className="paper-metric-sub">{` (${activity.active_rate_pct}%)`}</small>
              )}
            </div>
            <div className="paper-metric-note">
              {label(`成交 ${format(activity?.total_fills)} 笔 · 成交额 ${format(activity?.total_volume)} USDT`, `${format(activity?.total_fills)} fills · ${format(activity?.total_volume)} USDT volume`)}
            </div>
          </div>

          <div className="paper-metric">
            <div className="paper-metric-title">{label('MCP 工具调用量', 'MCP tool calls')}<span>%</span></div>
            <div className="paper-metric-value">
              {format(calls?.total_calls)}
              {calls?.success_rate_pct != null && (
                <small className="paper-metric-sub">{` (${calls.success_rate_pct}%)`}</small>
              )}
            </div>
            <div className="paper-metric-note">
              {label(`成功 ${format(calls?.success_calls)} · 失败 ${format(calls?.error_calls)} · 平均 ${format(calls?.avg_duration_ms)} ms`, `${format(calls?.success_calls)} OK · ${format(calls?.error_calls)} err · avg ${format(calls?.avg_duration_ms)} ms`)}
            </div>
          </div>

          <div className="paper-metric">
            <div className="paper-metric-title">{label('平仓胜率 & 成本', 'Win rate & costs')}<span>USDT</span></div>
            <div className="paper-metric-value">
              {perf?.win_rate != null ? `${perf.win_rate}%` : '—'}
            </div>
            <div className="paper-metric-note">
              {label(`胜 ${format(perf?.win_count)} / 负 ${format(perf?.loss_count)} · 手续费 ${format(perf?.fees)} · 利息 ${format(perf?.interest_paid)}`, `${format(perf?.win_count)}W / ${format(perf?.loss_count)}L · Fee ${format(perf?.fees)} · Int ${format(perf?.interest_paid)}`)}
            </div>
          </div>
        </div>

        <div className="paper-analytics-grid">
          <Card size="small" className="paper-records-card" title={label('收益曲线与手续费（按日）', 'Equity curve & fees (daily)')} extra={<span className="paper-cell-note">{label('历史已实现净盈亏扣除每日利息', 'Realized net PnL minus daily interest')}</span>}>
            <EChartBox option={equityOption} emptyText={label('当前周期暂无每日成交收益记录', 'No daily realized PnL yet in this period')} />
          </Card>

          <Card size="small" className="paper-records-card" title={label('调用量与交易活跃趋势', 'Call volume & fill activity')} extra={<span className="paper-cell-note">{label('记录自迁移上线后的 MCP 与 HTTP 调用', 'Tracks MCP & HTTP tool invocations')}</span>}>
            <EChartBox option={activityCallOption} emptyText={label('暂无工具调用或日成交数据', 'No tool calls or daily fills recorded yet')} />
          </Card>
        </div>

        <div className="paper-analytics-grid">
          <Card size="small" className="paper-records-card" title={label('活跃用户与盈亏榜', 'Active users & leaderboard')} extra={<span className="paper-cell-note">{label('点击“看分析”可下钻到个人曲线', 'Click Inspect to filter by user')}</span>}>
            <Table
              size="small"
              rowKey={(r) => `${r.namespace}:${r.user_id}`}
              dataSource={activity?.top_users || []}
              pagination={{ pageSize: 8, hideOnSinglePage: true, showSizeChanger: false }}
              scroll={{ x: 640 }}
              locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={label('当前范围暂无账户数据', 'No accounts in scope')} /> }}
              columns={[
                {
                  title: label('用户', 'User'),
                  dataIndex: 'user_id',
                  width: 150,
                  render: (v, r) => (
                    <div className="paper-cell-stack">
                      <strong>{r.name || v}{r.account_type === 'bot' && <Tag color="blue" style={{ marginLeft: 6 }}>Bot</Tag>}</strong>
                      <span className="paper-cell-note">{v}</span>
                    </div>
                  ),
                },
                {
                  title: label('收益率', 'Return'),
                  dataIndex: 'return_pct',
                  align: 'right',
                  sorter: (a, b) => (a.return_pct ?? -Infinity) - (b.return_pct ?? -Infinity),
                  render: (v) => <span className={'paper-number' + pnlClass(v)}>{formatPct(v, zh)}</span>,
                },
                {
                  title: label('总盈亏', 'PnL'),
                  dataIndex: 'performance_pnl',
                  align: 'right',
                  sorter: (a, b) => (a.performance_pnl ?? -Infinity) - (b.performance_pnl ?? -Infinity),
                  render: (v) => <span className={'paper-number' + pnlClass(v)}>{formatSigned(v, zh)}</span>,
                },
                {
                  title: label('成交 / 胜率', 'Fills / Win'),
                  align: 'right',
                  render: (_, r) => (
                    <div className="paper-cell-stack paper-align-right">
                      <span className="paper-number">{format(r.fill_count)}</span>
                      <span className="paper-cell-note">{r.win_rate != null ? `${r.win_rate}%` : '—'}</span>
                    </div>
                  ),
                },
                {
                  title: label('成交额', 'Volume'),
                  dataIndex: 'volume',
                  align: 'right',
                  render: (v) => <span className="paper-number">{format(v)}</span>,
                },
                {
                  title: label('最近交易', 'Last trade'),
                  dataIndex: 'last_trade_at',
                  width: 135,
                  render: (v) => <span className="paper-cell-note">{formatTime(v, zh)}</span>,
                },
                {
                  title: '',
                  width: 82,
                  render: (_, r) => onSelectAccount && (
                    <Button size="small" type="link" onClick={() => onSelectAccount(r.namespace, r.user_id)}>
                      {label('看分析', 'Inspect')}
                    </Button>
                  ),
                },
              ]}
            />
          </Card>

          <Card size="small" className="paper-records-card" title={label('工具调用分布', 'Tool call breakdown')} extra={<span className="paper-cell-note">{label(`共 ${format(calls?.total_calls)} 次调用`, `${format(calls?.total_calls)} total calls`)}</span>}>
            <Table
              size="small"
              rowKey="tool"
              dataSource={calls?.by_tool || []}
              pagination={{ pageSize: 8, hideOnSinglePage: true, showSizeChanger: false }}
              scroll={{ x: 420 }}
              locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={label('暂无 MCP 工具调用记录', 'No tool calls recorded yet')} /> }}
              columns={[
                { title: label('工具名', 'Tool'), dataIndex: 'tool', render: (v) => <code>{v}</code> },
                { title: label('总次数', 'Calls'), dataIndex: 'total', align: 'right', sorter: (a, b) => a.total - b.total, render: (v) => <span className="paper-number">{format(v)}</span> },
                { title: label('成功', 'OK'), dataIndex: 'success', align: 'right', render: (v) => <span className="paper-number paper-positive">{format(v)}</span> },
                { title: label('失败', 'Err'), dataIndex: 'error', align: 'right', render: (v) => <span className={'paper-number' + (v > 0 ? ' paper-negative' : '')}>{format(v)}</span> },
                { title: label('平均耗时', 'Avg ms'), dataIndex: 'avg_duration_ms', align: 'right', render: (v) => <span className="paper-number">{format(v)} ms</span> },
              ]}
            />
          </Card>
        </div>

        <Card size="small" className="paper-records-card" title={label('标的统计分析', 'Symbol analytics')} extra={<span className="paper-cell-note">{label('成交次数、交易人数、成交额、已实现盈亏、胜率与当前净敞口', 'Fills, traders, volume, realized PnL, win rate & open exposure')}</span>}>
          <div className="paper-symbol-analytics-body">
            {symbolOption && (
              <EChartBox option={symbolOption} height={Math.max(220, Math.min(360, ((data?.symbols || []).slice(0, 10).length) * 34 + 60))} emptyText="" />
            )}
            <Table
              size="small"
              rowKey={(r) => `${r.symbol}:${r.market_type}`}
              dataSource={data?.symbols || []}
              pagination={{ pageSize: 10, hideOnSinglePage: true, showSizeChanger: false }}
              scroll={{ x: 900 }}
              locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={label('当前周期暂无标的成交记录', 'No symbol trades in this period')} /> }}
              columns={[
                {
                  title: label('标的', 'Symbol'),
                  dataIndex: 'symbol',
                  width: 150,
                  render: (v, r) => (
                    <Space size={6}>
                      <strong>{v}</strong>
                      <Tag>{r.market_type === 'swap' ? label('永续', 'Swap') : label('现货', 'Spot')}</Tag>
                    </Space>
                  ),
                },
                { title: label('成交笔数', 'Fills'), dataIndex: 'fill_count', align: 'right', sorter: (a, b) => a.fill_count - b.fill_count, render: (v) => <span className="paper-number">{format(v)}</span> },
                { title: label('交易人数', 'Traders'), dataIndex: 'trader_count', align: 'right', render: (v) => <span className="paper-number">{format(v)}</span> },
                { title: label('成交额 (USDT)', 'Volume'), dataIndex: 'volume', align: 'right', sorter: (a, b) => a.volume - b.volume, render: (v) => <span className="paper-number">{format(v)}</span> },
                { title: label('手续费', 'Fees'), dataIndex: 'fees', align: 'right', render: (v) => <span className="paper-number">{format(v)}</span> },
                { title: label('已实现净盈亏', 'Realized PnL'), dataIndex: 'realized_net', align: 'right', sorter: (a, b) => a.realized_net - b.realized_net, render: (v) => <span className={'paper-number' + pnlClass(v)}>{formatSigned(v, zh)}</span> },
                {
                  title: label('胜率 (胜/负)', 'Win rate'),
                  align: 'right',
                  render: (_, r) => r.win_rate != null ? `${r.win_rate}% (${r.win_count}/${r.loss_count})` : '—',
                },
                { title: label('强平', 'Liq'), dataIndex: 'liquidation_count', align: 'right', render: (v) => <span className={'paper-number' + (v > 0 ? ' paper-negative' : '')}>{format(v)}</span> },
                {
                  title: label('当前多 / 空 / 现货敞口', 'Open exposure'),
                  align: 'right',
                  render: (_, r) => {
                    const parts = [];
                    if (r.open_long_count) parts.push(`${label('多', 'L')} ${r.open_long_count} (${format(r.open_long_notional)})`);
                    if (r.open_short_count) parts.push(`${label('空', 'S')} ${r.open_short_count} (${format(r.open_short_notional)})`);
                    if (r.open_spot_count) parts.push(`${label('现', 'Spot')} ${r.open_spot_count} (${format(r.open_spot_value)})`);
                    return <span className="paper-cell-note">{parts.join(' · ') || '—'}</span>;
                  },
                },
              ]}
            />
          </div>
        </Card>
      </div>
    </Spin>
  );
}
