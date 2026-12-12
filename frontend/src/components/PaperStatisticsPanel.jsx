import React, { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Collapse, Select, Space, Spin, Tag } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import { api } from '../lib/api';
import { useLatestRequest } from '../hooks/useLatestRequest';
import { formatPaperAmount, paperValuationUnavailableLabel } from '../lib/paperDisplay';

const REASONS = {
  history_processing: ['历史正在分批补算', 'Historical statistics are being rebuilt'],
  unverified_account_epoch: ['账户周期证据不足', 'Account cycle evidence is incomplete'],
  missing_cycle_evidence: ['缺少持仓周期或数量证据', 'Missing position cycle or quantity evidence'],
  missing_entry_evidence: ['缺少开仓证据', 'Missing entry evidence'],
  missing_fee: ['缺少手续费记录', 'Missing fee records'],
  missing_realized_pnl: ['缺少已实现盈亏记录', 'Missing realized PnL evidence'],
  missing_interest: ['缺少利息记录', 'Missing interest records'],
  missing_fill_evidence: ['缺少实际成交证据', 'Missing fill evidence'],
  unverified_fill: ['部分成交来源无法核实', 'Some fill origins cannot be verified'],
  unreadable_event: ['部分历史记录无法读取', 'Some historical events cannot be read'],
  reused_closed_cycle: ['历史持仓周期存在冲突', 'Conflicting historical position cycles'],
  current_valuation_incomplete: ['当前估值或本金证据不完整', 'Current valuation or capital evidence is incomplete'],
  paper_capital_unverified: ['本金证据不足，本轮总盈亏无法计算', 'Capital evidence is incomplete; cycle PnL is unavailable'],
  missing_price_observation: ['缺少当前持仓的行情观察时间', 'Missing price observation times for current holdings'],
  excluded_venue: ['部分持仓来源不在现有统计范围内', 'Some holding origins are outside the existing scope'],
  unresolved_origin: ['部分持仓来源无法核实', 'Some holding origins cannot be verified'],
  ledger_history_mismatch: ['历史记录与账户累计金额不一致，需补全证据', 'Historical records do not reconcile to account totals'],
  paper_upgrade_pending: ['账本升级尚未完成，完整统计暂不可用', 'Account ledger upgrade is pending; full statistics unavailable'],
};

export default function PaperStatisticsPanel({ namespace, userId, revision, zh }) {
  const [period, setPeriod] = useState('current_cycle');
  const [response, setResponse] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const { begin, cancel } = useLatestRequest();
  const scope = JSON.stringify([namespace, userId, period]);
  const data = response?.scope === scope ? response.value : null;
  const label = (cn, en) => (zh ? cn : en);
  const format = (value) => formatPaperAmount(value, zh);

  const load = useCallback(async () => {
    const signal = begin();
    if (!signal) return;
    setLoading(true);
    try {
      const { data: value } = await api.get('/mcp/paper/statistics', {
        signal,
        params: { ...(namespace ? { namespace } : {}), ...(userId ? { user_id: userId } : {}), period },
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
    Promise.resolve().then(() => {
      if (active) load();
    });
    return () => {
      active = false;
      cancel();
    };
  }, [load, revision, cancel]);

  useEffect(() => {
    if (data?.status !== 'processing') return;
    const timer = setTimeout(load, 5000);
    return () => clearTimeout(timer);
  }, [data, load]);

  const current = data?.current;
  const perf = data?.performance;
  const timestamp = (value) => (value == null ? '—' : new Date(value * 1000).toLocaleString(zh ? 'zh-CN' : 'en-US'));
  const valuationUnknownText = paperValuationUnavailableLabel(zh);

  const metrics = [
    ['net_equity', label('当前净资产', 'Net equity'), label('扣除负债后的权益', 'Equity after debt')],
    ['available_cash', label('当前可用资金', 'Available cash'), label('已扣除挂单预留', 'After order reservations')],
    ['debt', label('当前借款负债', 'Outstanding debt'), label('仅本金，不含未清欠息', 'Principal only')],
    [
      'performance_pnl',
      label('本轮总盈亏', 'Cycle total PnL'),
      current?.competition_capital != null
        ? label(`有效本金 ${format(current.competition_capital)} USDT`, `Capital ${format(current.competition_capital)} USDT`)
        : label('含合约浮盈，排除资金调整', 'Includes open PnL'),
    ],
  ];

  const returnPctLabel =
    current?.return_pct == null
      ? null
      : `${current.return_pct > 0 ? '+' : ''}${Number(current.return_pct).toLocaleString(zh ? 'zh-CN' : 'en-US', { maximumFractionDigits: 2 })}%`;

  const summaryText =
    !data
      ? ''
      : zh && typeof data.summary === 'string'
        ? data.summary
        : data.status === 'processing'
          ? 'Historical statistics are being rebuilt; complete totals are not ready.'
          : perf?.closed_count == null
            ? 'Some history is incomplete; unavailable metrics are shown separately.'
            : !perf.closed_count
              ? 'No fully closed trades in this period. Win rate is unavailable.'
              : `${perf.closed_count} closed trades, ${perf.win_count} profitable, ${format(perf.win_rate)}% win rate.`;

  const restrictedCount = current?.restricted_accounts;
  const bankruptCount = current?.bankrupt_accounts;
  const interestDueTotal = current?.interest_due_total;

  return (
    <div className="paper-statistics" aria-label={label('完整交易统计', 'Complete trading statistics')} aria-busy={loading}>
      <div className="paper-section-heading">
        <h3>{label('资金与交易概览', 'Capital & trading overview')}</h3>
        <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={load}>
          {label('刷新统计', 'Refresh')}
        </Button>
      </div>

      {error ? <Alert type="error" showIcon title={error} /> : null}

      <div className="paper-metrics">
        {metrics.map(([key, title, note]) => {
          const val = current?.[key];
          const isNullVal = data && val == null;
          const toneClass =
            key === 'performance_pnl' && val != null
              ? Number(val) > 0
                ? ' paper-positive'
                : Number(val) < 0
                  ? ' paper-negative'
                  : ''
              : key === 'net_equity' && val != null && Number(val) < 0
                ? ' paper-negative'
                : '';
          return (
            <div key={key} className="paper-metric">
              <div className="paper-metric-title">
                <span>{title}</span>
                {key === 'performance_pnl' && returnPctLabel ? (
                  <Tag color={current.return_pct >= 0 ? 'green' : 'red'} style={{ margin: 0 }}>
                    {returnPctLabel}
                  </Tag>
                ) : (
                  <span>USDT</span>
                )}
              </div>
              <div className={`paper-metric-value${toneClass}`}>{format(val)}</div>
              <div className="paper-metric-note">
                {isNullVal
                  ? data?.status === 'processing'
                    ? label('统计补算中', 'Rebuilding statistics')
                    : valuationUnknownText
                  : note}
              </div>
            </div>
          );
        })}
      </div>

      <div className="paper-balance-strip">
        <div>
          <span>{label('账本现金', 'Ledger cash')}</span>
          <strong className={current?.cash != null && Number(current.cash) < 0 ? 'paper-negative' : ''}>
            {format(current?.cash)} <small>USDT</small>
          </strong>
        </div>
        <div>
          <span>{label('未清欠息', 'Interest due')}</span>
          <strong className={interestDueTotal != null && Number(interestDueTotal) > 0 ? 'paper-warning' : ''}>
            {format(interestDueTotal)} <small>USDT</small>
          </strong>
        </div>
        <div>
          <span>{label('持仓保证金', 'Position margin')}</span>
          <strong>
            {format(current?.used_margin)} <small>USDT</small>
          </strong>
        </div>
        <div>
          <span>{label('挂单预留', 'Reserved cash')}</span>
          <strong>
            {format(current?.reserved_cash)} <small>USDT</small>
          </strong>
        </div>
        <div>
          <span>{label('合约浮盈', 'Open perp PnL')}</span>
          <strong
            className={
              current?.unrealized_pnl != null
                ? Number(current.unrealized_pnl) > 0
                  ? 'paper-positive'
                  : Number(current.unrealized_pnl) < 0
                    ? 'paper-negative'
                    : ''
                : ''
            }
          >
            {format(current?.unrealized_pnl)} <small>USDT</small>
          </strong>
        </div>
      </div>

      <div className="paper-statistics-period">
        <Space wrap size={8}>
          <strong>{label('期间交易表现', 'Performance over time')}</strong>
          <Select
            size="small"
            aria-label={label('统计期间', 'Statistics period')}
            value={period}
            onChange={setPeriod}
            options={[
              { value: 'current_cycle', label: label('本轮', 'Current cycle') },
              { value: '7d', label: label('近 7 天', 'Last 7 days') },
              { value: '30d', label: label('近 30 天', 'Last 30 days') },
              { value: 'all', label: label('全部历史', 'All history') },
            ]}
          />
        </Space>
        <span className="tabular-num">
          {period === 'current_cycle' ? (
            <>
              {label('各账户开户或最近重置起', 'Since creation or last reset')}
              {data?.period_start != null ? ` (${timestamp(data.period_start)})` : ''}
            </>
          ) : data?.period_start != null ? (
            timestamp(data.period_start)
          ) : (
            label('完整历史', 'All history')
          )}{' '}
          → {timestamp(data?.period_end)}
        </span>
      </div>

      <div className="paper-period-metrics">
        {[
          [label('已实现净收益（含息）', 'Realized net (after interest)'), perf?.realized_net_after_interest, 'USDT'],
          [label('已实现交易净收益', 'Realized trading net'), perf?.realized_net, 'USDT'],
          [label('期间手续费', 'Fees paid'), perf?.fees, 'USDT'],
          [label('期间已付利息', 'Interest paid'), perf?.interest_paid, 'USDT'],
          [label('实际成交次数', 'Fills'), perf?.fill_count, ''],
          [label('完整结束交易', 'Closed trades'), perf?.closed_count, ''],
          [label('胜率', 'Win rate'), perf?.win_rate, '%'],
          [label('爆仓次数', 'Liquidations'), perf?.liquidation_count, ''],
        ].map(([title, value, unit]) => (
          <div key={title}>
            <span>{title}</span>
            <strong>
              {format(value)} <small>{value == null ? '' : unit}</small>
            </strong>
          </div>
        ))}
      </div>

      <div className="paper-account-state-line">
        <Space wrap size={6}>
          <Tag>
            {label('覆盖账户 ', 'Covered ')}
            {format(data?.coverage?.covered)} / {format(data?.coverage?.accounts)}
          </Tag>
          <Tag color="green">
            {label('正常 ', 'Active ')}
            {format(current?.active_accounts)}
          </Tag>
          <Tag color={restrictedCount != null && Number(restrictedCount) > 0 ? 'orange' : 'default'}>
            {label('欠息受限 ', 'Restricted ')}
            {format(restrictedCount)}
          </Tag>
          <Tag color={bankruptCount != null && Number(bankruptCount) > 0 ? 'red' : 'default'}>
            {label('破产 ', 'Bankrupt ')}
            {format(bankruptCount)}
          </Tag>
          {interestDueTotal != null && Number(interestDueTotal) > 0 ? (
            <Tag color="orange">
              {label('合计欠息 ', 'Interest due ')}
              {format(interestDueTotal)} USDT
            </Tag>
          ) : null}
        </Space>
        <span className="tabular-num">
          {label('行情最早观察：', 'Oldest mark: ')}
          {timestamp(current?.oldest_mark_at)}
        </span>
      </div>

      {summaryText ? (
        <Alert
          type={data?.status === 'partial' ? 'warning' : 'info'}
          showIcon
          icon={data?.status === 'processing' ? <Spin size="small" /> : undefined}
          title={summaryText}
          description={(data?.reason_codes || []).map((code) => REASONS[code]?.[zh ? 0 : 1] || code).join('；') || undefined}
        />
      ) : null}

      <Collapse
        ghost
        size="small"
        items={[
          {
            key: 'method',
            label: label('查看收益与统计口径说明', 'How statistics are calculated'),
            children: (
              <p className="paper-cell-note" style={{ margin: 0, lineHeight: 1.6 }}>
                {label(
                  '收益已扣对应的开平仓手续费，不要再减一次期间手续费。分批平仓合并到完整交易，全部平仓后才计胜率；利息按账户单列。借还款、转账和重置补款不算收益。时间筛选只影响本区期间指标，下方明细保留各自分页。',
                  'Net income already deducts entry and exit fees. Partial exits count as one trade once fully closed. Interest stays at account level. Loans, transfers and reset capital are not income.',
                )}
              </p>
            ),
          },
        ]}
      />
    </div>
  );
}
