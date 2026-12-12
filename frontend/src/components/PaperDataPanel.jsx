import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Empty, Segmented, Space, Table, Tag, Tooltip } from 'antd';
import { ArrowDownOutlined, ArrowUpOutlined, ReloadOutlined } from '@ant-design/icons';
import { api } from '../lib/api';
import { useLatestRequest } from '../hooks/useLatestRequest';
import {
  formatPaperAmount,
  paperFilterCount,
  paperValuationIncomplete,
  paperValuationUnavailableLabel,
} from '../lib/paperDisplay';
import { resolvePaperPositionPermissions } from '../lib/paperPositionAdjustment';
import PaperPositionAdjustModal from './PaperPositionAdjustModal';
import PaperStatisticsPanel from './PaperStatisticsPanel';
import './PaperTradingPanel.css';

const FIRST_PAGE = {};

export default function PaperDataPanel({ namespace, userId, revision, zh, maxLeverage, onChanged }) {
  const label = (cn, en) => (zh ? cn : en);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [activeSegment, setActiveSegment] = useState('positions');
  const [pagination, setPagination] = useState(null);
  const sameScope = pagination?.namespace === namespace && pagination?.userId === userId;
  const cursor = sameScope ? pagination.cursor : FIRST_PAGE;
  const [adjusting, setAdjusting] = useState(null);
  const [statisticsRevision, setStatisticsRevision] = useState(0);
  const pendingPositionIntents = useRef(new Map());
  const { begin, cancel } = useLatestRequest();
  const currentView = useRef(null);

  const load = useCallback(
    async (pageCursor = {}) => {
      const signal = begin();
      if (!signal) return;
      setLoading(true);
      try {
        const { data: next } = await api.get('/mcp/paper/dashboard', {
          signal,
          params: {
            ...(namespace ? { namespace } : {}),
            ...(userId ? { user_id: userId } : {}),
            ...pageCursor,
            limit: 100,
          },
        });
        if (!signal.aborted) {
          setData(next);
          setPagination({ namespace, userId, cursor: pageCursor });
          setError('');
          return true;
        }
      } catch (err) {
        if (!signal.aborted) {
          setError(err.message);
          return false;
        }
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [namespace, userId, begin],
  );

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
    currentView.current = async () => {
      const results = await Promise.all([load(cursor), onChanged?.()]);
      setStatisticsRevision((value) => value + 1);
      if (results.includes(false)) throw new Error('Paper list refresh failed');
    };
    return () => {
      currentView.current = null;
    };
  }, [load, cursor, onChanged]);

  const format = (v) => formatPaperAmount(v, zh);
  const number = (v) => <span className="paper-number">{format(v)}</span>;
  const pnl = (v) => (
    <span className={'paper-number ' + (v == null ? '' : Number(v) > 0 ? 'paper-positive' : Number(v) < 0 ? 'paper-negative' : '')}>
      {v != null && Number(v) > 0 ? '+' : ''}
      {format(v)}
    </span>
  );
  const time = (v) => (v ? new Date(v * 1000).toLocaleString(zh ? 'zh-CN' : 'en-US', { timeZone: 'Asia/Shanghai' }) : '—');

  const positions = (data?.accounts || []).flatMap((a) => [
    ...(a.positions || []).map((p) => ({
      ...p,
      namespace: a.namespace,
      user_id: a.user_id,
      account_name: a.name,
      account_type: a.account_type,
      account_available_cash: a.available_cash,
      account_status: a.account_status,
      restriction_reason: a.restriction_reason,
      interest_due: a.interest_due,
      allowed_actions: a.allowed_actions,
      recovery_actions: a.recovery_actions,
      can_reset: a.can_reset,
      account_epoch: a.account_epoch,
      market_type: 'swap',
    })),
    ...(a.spot || []).map((p) => ({
      ...p,
      namespace: a.namespace,
      user_id: a.user_id,
      account_name: a.name,
      account_type: a.account_type,
      account_status: a.account_status,
      market_type: 'spot',
      side: 'LONG',
    })),
  ]);

  const stateMap = {
    open: label('待成交', 'Open'),
    filled: label('已成交', 'Filled'),
    cancelled: label('已撤销', 'Cancelled'),
    rejected: label('失败', 'Rejected'),
  };

  const actionsMap = {
    buy: label('买入', 'Buy'),
    sell: label('卖出', 'Sell'),
    open_long: label('开多', 'Open long'),
    open_short: label('开空', 'Open short'),
    close_long: label('平多', 'Close long'),
    close_short: label('平空', 'Close short'),
  };

  const typesMap = {
    market: label('市价', 'Market'),
    limit: label('限价', 'Limit'),
    stop_loss: label('止损', 'Stop loss'),
    take_profit: label('止盈', 'Take profit'),
  };

  const kindsMap = {
    interest: label('扣息', 'Interest'),
    interest_restricted: label('欠息受限', 'Restricted'),
    interest_restriction_lifted: label('解除受限', 'Restriction cleared'),
    restricted_recovered: label('解除受限', 'Restriction cleared'),
    interest_offset: label('欠息冲抵', 'Interest offset'),
    bankruptcy: label('破产', 'Bankruptcy'),
    bankruptcy_recovered: label('破产恢复', 'Restored from bankruptcy'),
    reset: label('下海', 'Reset'),
    transfer_in: label('转入', 'Transfer in'),
    transfer_out: label('转出', 'Transfer out'),
    order_filled: label('自动成交', 'Automatic fill'),
    liquidation: label('爆仓', 'Liquidation'),
    order_rejected: label('委托失败', 'Rejected order'),
    admin_adjustment: label('后台调整', 'Admin adjustment'),
    bot_created: label('Bot 开户', 'Bot created'),
    create: label('开户', 'Account created'),
    place_order: label('挂单', 'Order placed'),
    edit_order: label('改单', 'Order edited'),
    cancel_order: label('撤单', 'Order cancelled'),
    set_protection: label('设置止盈止损', 'Protection set'),
    borrow: label('借款', 'Borrow'),
    repay: label('还款', 'Repay'),
    set_leverage: label('调整仓位杠杆', 'Position leverage'),
    add_margin: label('追加保证金', 'Margin added'),
    reduce_margin: label('减少保证金', 'Margin reduced'),
  };

  const eventTagColor = (kind) => {
    if (['liquidation', 'bankruptcy', 'order_rejected'].includes(kind)) return 'red';
    if (kind === 'interest_restricted') return 'orange';
    if (kind === 'interest_offset') return 'blue';
    if (['order_filled', 'bankruptcy_recovered', 'restricted_recovered', 'interest_restriction_lifted'].includes(kind)) {
      return 'green';
    }
    return 'default';
  };

  const incompleteAccounts = (data?.accounts || []).filter(paperValuationIncomplete).length;
  const filteredResources = (data?.accounts || []).reduce((sum, account) => sum + (paperFilterCount(account.filter) || 0), 0);
  const skippedRecords = ['accounts', 'orders', 'events'].reduce(
    (sum, key) => sum + (data?.pages?.[key]?.skipped_records?.length || 0),
    0,
  );
  const isPartialScope = data?.status === 'partial' || data?.scan_complete === false;
  const hasNext =
    sameScope &&
    (data?.scan_complete === false || Object.values(data?.next_cursor || {}).some((value) => value != null));

  const valuationAlertDescription =
    filteredResources > 0
      ? label(
          `本页过滤 ${filteredResources} 项历史资源；${incompleteAccounts} 个账户${paperValuationUnavailableLabel(zh)}，缺项显示为 —。被过滤资源的资金占用仍保留。`,
          `${filteredResources} historical resources filtered; ${incompleteAccounts} accounts have ${paperValuationUnavailableLabel(zh).toLowerCase()} shown as —.`,
        )
      : label(
          `本页有 ${incompleteAccounts} 个账户${paperValuationUnavailableLabel(zh)}，缺项显示为 —，可在「账户管理」展开查看具体原因。`,
          `${incompleteAccounts} accounts on this page have ${paperValuationUnavailableLabel(zh).toLowerCase()} shown as —.`,
        );

  const tableProps = {
    size: 'small',
    loading,
    pagination: { pageSize: 8, hideOnSinglePage: true },
    locale: {
      emptyText: (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={label('当前范围暂无记录', 'No records in this scope')} />
      ),
    },
  };

  const accountCell = (v, r) => (
    <div className="paper-cell-stack">
      <span>
        {r.account_name || v}
        {r.account_type === 'bot' ? <Tag color="blue" style={{ marginInlineStart: 6 }}>Bot</Tag> : null}
      </span>
      {r.account_name ? <span className="paper-cell-note">{v}</span> : null}
    </div>
  );

  const symbolCell = (_, r) => (
    <div className="paper-cell-stack">
      <strong>{r.symbol}</strong>
      <span className="paper-cell-note">
        {r.exchange} · {r.market_type === 'spot' ? label('现货', 'Spot') : r.market_type === 'swap' ? label('永续', 'Perpetual') : r.market_type}
      </span>
    </div>
  );

  const renderPositionAction = (_, r) => {
    if (r.market_type !== 'swap' || !r.resource_id) return '—';
    const perms = resolvePaperPositionPermissions(r);
    const disabled = !perms.canAdjust;
    const disabledReason = !perms.known
      ? label('状态信息待更新，暂不可调整', 'Status pending update')
      : perms.status === 'bankrupt'
        ? label('破产态禁止调整仓位', 'Bankrupt accounts cannot adjust positions')
        : label('当前状态不允许调整仓位', 'Position adjustment not allowed');

    const button = (
      <Button size="small" disabled={disabled} onClick={() => setAdjusting(r)}>
        {label('调整仓位', 'Adjust')}
      </Button>
    );
    return disabled ? <Tooltip title={disabledReason}>{button}</Tooltip> : button;
  };

  return (
    <section className="paper-data-panel" aria-label={label('Paper 交易统计', 'Paper trading statistics')}>
      <PaperStatisticsPanel
        namespace={namespace}
        userId={userId}
        revision={`${revision}:${statisticsRevision}`}
        zh={zh}
      />

      {error ? <Alert type="error" showIcon title={error} /> : null}
      {isPartialScope ? (
        <Alert
          type="info"
          showIcon
          title={label('当前明细范围不完整，仅展示本页已扫描记录', 'Partial scope: showing current scanned page only')}
          description={
            data?.summary ? (
              <Space size={6} wrap>
                <span className="tabular-num">
                  {label(
                    `本页账户 ${data.summary.account_count ?? 0}/${data.account_total ?? data.summary.account_count ?? 0}`,
                    `Page accounts ${data.summary.account_count ?? 0}/${data.account_total ?? data.summary.account_count ?? 0}`,
                  )}
                </span>
                <Tag color="green" className="tabular-num" style={{ margin: 0 }}>
                  {label('正常 ', 'Active ')}
                  {data.summary.active_accounts ?? '—'}
                </Tag>
                <Tag color="orange" className="tabular-num" style={{ margin: 0 }}>
                  {label('欠息受限 ', 'Restricted ')}
                  {data.summary.restricted_accounts ?? '—'}
                </Tag>
                <Tag color="red" className="tabular-num" style={{ margin: 0 }}>
                  {label('破产 ', 'Bankrupt ')}
                  {data.summary.bankrupt_accounts ?? '—'}
                </Tag>
                <Tag color={Number(data.summary.interest_due_total || 0) > 0 ? 'orange' : 'default'} className="tabular-num" style={{ margin: 0 }}>
                  {label('本页欠息 ', 'Page interest due ')}
                  {format(data.summary.interest_due_total)} USDT
                </Tag>
              </Space>
            ) : null
          }
        />
      ) : null}
      {incompleteAccounts > 0 || filteredResources > 0 ? (
        <Alert
          type="info"
          showIcon
          title={label('部分历史或估值未知', 'Some history or valuations unavailable')}
          description={valuationAlertDescription}
        />
      ) : null}
      {skippedRecords > 0 ? (
        <Alert
          type="warning"
          showIcon
          title={label('部分明细记录已跳过', 'Some detail records were skipped')}
          description={label(
            `有 ${skippedRecords} 条超大明细记录已跳过；上方统计独立覆盖全部账户。`,
            `${skippedRecords} oversized detail records were skipped; statistics above cover all matching accounts.`,
          )}
        />
      ) : null}

      <Card className="panel-card paper-records-card" size="small">
        <div className="paper-records-head">
          <Segmented
            value={activeSegment}
            onChange={setActiveSegment}
            options={[
              { value: 'positions', label: `${label('持仓', 'Positions')}${data ? ` (${positions.length})` : ''}` },
              {
                value: 'orders',
                label: `${label('委托与止盈止损', 'Orders')}${data ? ` (${data?.orders?.length ?? 0})` : ''}`,
              },
              {
                value: 'events',
                label: `${label('资金与成交记录', 'Activity')}${data ? ` (${data?.events?.length ?? 0})` : ''}`,
              },
              { value: 'ranking', label: label('收益率榜', 'Returns') },
              { value: 'resets', label: label('下海榜', 'Resets') },
            ]}
          />
          <Button size="small" icon={<ReloadOutlined />} onClick={() => load()} loading={loading}>
            {label('刷新明细', 'Refresh')}
          </Button>
        </div>

        {activeSegment === 'positions' ? (
          <Table
            {...tableProps}
            rowKey={(r) => [r.namespace, r.user_id, r.resource_id || r.episode_id || [r.exchange, r.symbol, r.side].join(':')].join(':')}
            dataSource={positions}
            scroll={{ x: 1120 }}
            columns={[
              { title: label('账户', 'Account'), dataIndex: 'user_id', render: accountCell, width: 160 },
              { title: label('标的', 'Symbol'), render: symbolCell, width: 155 },
              {
                title: label('方向', 'Side'),
                dataIndex: 'side',
                width: 80,
                render: (v) =>
                  v === 'LONG' || v === 'SHORT' ? (
                    <Tag color={v === 'LONG' ? 'green' : 'red'} icon={v === 'LONG' ? <ArrowUpOutlined /> : <ArrowDownOutlined />}>
                      {v === 'LONG' ? label('多', 'Long') : label('空', 'Short')}
                    </Tag>
                  ) : (
                    v || '—'
                  ),
              },
              { title: label('数量', 'Qty'), dataIndex: 'amount', render: number, align: 'right' },
              { title: label('开仓 / 成本价', 'Entry'), dataIndex: 'entry_price', render: number, align: 'right' },
              { title: label('观察价', 'Mark'), dataIndex: 'mark_price', render: number, align: 'right' },
              { title: label('合约浮盈', 'Unrealized PnL'), dataIndex: 'unrealized_pnl', render: pnl, align: 'right' },
              {
                title: label('杠杆 / 保证金', 'Lev / Margin'),
                align: 'right',
                render: (_, r) => (
                  <div className="paper-cell-stack paper-align-right">
                    <span className="paper-number">{r.leverage != null ? `${format(r.leverage)}×` : '—'}</span>
                    <span className="paper-cell-note">{format(r.margin)}</span>
                  </div>
                ),
              },
              { title: label('行情时间', 'Mark time'), dataIndex: 'marked_at', render: (v) => <span className="paper-cell-note">{time(v)}</span>, width: 155 },
              { title: label('操作', 'Actions'), width: 100, fixed: 'right', render: renderPositionAction },
            ]}
          />
        ) : null}

        {activeSegment === 'orders' ? (
          <Table
            {...tableProps}
            rowKey={(r) => [r.namespace, r.user_id, r.order_id].join(':')}
            dataSource={data?.orders || []}
            scroll={{ x: 1020 }}
            columns={[
              { title: label('账户', 'Account'), dataIndex: 'user_id', width: 145 },
              { title: label('标的', 'Symbol'), render: symbolCell, width: 150 },
              { title: label('操作', 'Action'), dataIndex: 'action', render: (v) => actionsMap[v] || v },
              { title: label('类型', 'Type'), dataIndex: 'order_type', render: (v) => <Tag>{typesMap[v] || v}</Tag> },
              {
                title: label('数量', 'Qty'),
                align: 'right',
                render: (_, r) => (r.close_all ? label('全部', 'All') : number(r.amount)),
              },
              { title: label('委托 / 触发价', 'Price'), align: 'right', render: (_, r) => number(r.price ?? r.trigger_price) },
              { title: label('占用 USDT', 'Reserved'), dataIndex: 'reserved_cash', render: number, align: 'right' },
              {
                title: label('状态', 'State'),
                dataIndex: 'state',
                width: 90,
                render: (v) => (
                  <Tag color={v === 'filled' ? 'green' : v === 'rejected' ? 'red' : v === 'open' ? 'blue' : 'default'}>
                    {stateMap[v] || v}
                  </Tag>
                ),
              },
              { title: label('成交价', 'Fill price'), align: 'right', render: (_, r) => number(r.fill?.price) },
            ]}
            expandable={{
              expandedRowRender: (r) => (
                <div className="paper-order-detail">
                  <span>
                    {label('委托 ID', 'Order ID')}: {r.order_id}
                  </span>
                  {r.oco_group ? <span>OCO: {r.oco_group}</span> : null}
                  {r.reason ? (
                    <span>
                      {label('说明', 'Note')}: {r.reason}
                    </span>
                  ) : null}
                </div>
              ),
            }}
          />
        ) : null}

        {activeSegment === 'events' ? (
          <Table
            {...tableProps}
            rowKey={(r) => [r.namespace, r.id].join(':')}
            dataSource={data?.events || []}
            scroll={{ x: 760 }}
            columns={[
              { title: label('时间', 'Time'), dataIndex: 'timestamp', render: (v) => <span className="paper-cell-note">{time(v)}</span>, width: 165 },
              { title: label('账户', 'Account'), dataIndex: 'user_id', width: 160 },
              {
                title: label('事件', 'Event'),
                dataIndex: 'kind',
                render: (v) => <Tag color={eventTagColor(v)}>{kindsMap[v] || actionsMap[v] || v}</Tag>,
              },
              { title: label('标的', 'Symbol'), render: (_, r) => r.payload?.symbol || r.payload?.fill?.symbol || '—' },
              { title: label('成交价', 'Fill price'), render: (_, r) => number(r.payload?.price ?? r.payload?.fill?.price), align: 'right' },
              { title: label('现金变动后', 'Cash after'), render: (_, r) => number(r.payload?.cash_after), align: 'right' },
            ]}
            expandable={{
              expandedRowRender: (r) => <pre className="paper-audit-json">{JSON.stringify(r.payload, null, 2)}</pre>,
            }}
          />
        ) : null}

        {activeSegment === 'ranking' ? (
          <>
            <p className="paper-table-caption">
              {label(
                '仅纳入完整、可核验的交易收益；充值、借款与转账不计为盈利。',
                'Only complete, verifiable trading returns. Funding, loans and transfers are not profit.',
              )}
              {(() => {
                const unrankedCount =
                  data?.rankings?.find((item) => item?.metric === 'return_pct')?.unranked_count ?? data?.unranked_count ?? 0;
                return unrankedCount > 0 ? ` ${label('未参与排名：', 'Excluded: ')}${unrankedCount}` : '';
              })()}
            </p>
            <Table
              {...tableProps}
              rowKey="participant_id"
              dataSource={data?.leaderboard || []}
              scroll={{ x: 640 }}
              columns={[
                {
                  title: label('排名', 'Rank'),
                  dataIndex: 'rank',
                  width: 75,
                  render: (v) => <span className={'paper-rank' + (v <= 3 ? ' paper-rank-top' : '')}>{v}</span>,
                },
                {
                  title: label('名称', 'Name'),
                  dataIndex: 'name',
                  render: (v, r) => (
                    <Space size={6}>
                      <span>{v}</span>
                      {r.account_type === 'bot' ? <Tag color="blue">Bot</Tag> : null}
                    </Space>
                  ),
                },
                { title: label('交易盈亏 · USDT', 'Trading PnL'), dataIndex: 'pnl', render: pnl, align: 'right' },
                {
                  title: label('收益率', 'Return'),
                  dataIndex: 'return_pct',
                  align: 'right',
                  render: (v) => (
                    <span className={'paper-number ' + (v > 0 ? 'paper-positive' : v < 0 ? 'paper-negative' : '')}>
                      {v == null ? '—' : `${v > 0 ? '+' : ''}${format(v)}%`}
                    </span>
                  ),
                },
                { title: label('最早行情时间', 'Oldest mark'), dataIndex: 'oldest_mark_at', render: (v) => <span className="paper-cell-note">{time(v)}</span>, align: 'right' },
              ]}
            />
          </>
        ) : null}

        {activeSegment === 'resets' ? (
          <Table
            {...tableProps}
            rowKey="participant_id"
            dataSource={data?.reset_leaderboard || []}
            columns={[
              { title: label('排名', 'Rank'), dataIndex: 'rank', width: 75, render: (v) => <span className="paper-rank">{v}</span> },
              { title: label('名称', 'Name'), dataIndex: 'name' },
              { title: label('累计下海次数', 'Lifetime resets'), dataIndex: 'reset_count', render: number, align: 'right' },
            ]}
          />
        ) : null}

        <div className="paper-records-footer">
          <span>
            {hasNext
              ? label('仅显示本页明细，上方统计已覆盖全部账户 · Binance 公开行情', 'Showing current page; statistics above cover all accounts')
              : label('Binance 公开行情 · 资金和撮合为模拟', 'Binance public quotes · simulated balances and execution')}
            {!isPartialScope && data?.summary ? (
              <>
                {' · '}
                <span className="tabular-num">
                  {label(
                    `本页 正常 ${data.summary.active_accounts ?? '—'} / 受限 ${data.summary.restricted_accounts ?? '—'} / 破产 ${data.summary.bankrupt_accounts ?? '—'} · 欠息 ${format(data.summary.interest_due_total)} USDT`,
                    `Page active ${data.summary.active_accounts ?? '—'} / restricted ${data.summary.restricted_accounts ?? '—'} / bankrupt ${data.summary.bankrupt_accounts ?? '—'} · interest due ${format(data.summary.interest_due_total)} USDT`,
                  )}
                </span>
              </>
            ) : null}
          </span>
          {hasNext ? (
            <Button
              size="small"
              loading={loading}
              onClick={() =>
                load({
                  account_cursor: data?.next_cursor?.accounts ?? cursor.account_cursor ?? 0,
                  order_cursor: data?.next_cursor?.orders ?? cursor.order_cursor ?? 0,
                  event_cursor: data?.next_cursor?.events ?? cursor.event_cursor ?? 0,
                  namespace_cursor: data?.next_cursor?.namespaces ?? cursor.namespace_cursor ?? '',
                })
              }
            >
              {label('继续扫描下一页', 'Next page')}
            </Button>
          ) : null}
        </div>
      </Card>

      {adjusting ? (
        <PaperPositionAdjustModal
          position={adjusting}
          maxLeverage={maxLeverage}
          pendingIntents={pendingPositionIntents}
          zh={zh}
          onClose={() => setAdjusting(null)}
          onCompleted={() => currentView.current?.()}
        />
      ) : null}
    </section>
  );
}
