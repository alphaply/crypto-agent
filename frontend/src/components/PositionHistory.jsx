import { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Empty,
  Form,
  Input,
  InputNumber,
  Modal,
  Pagination,
  Popconfirm,
  Select,
  Skeleton,
  Space,
  Tag,
  message,
} from 'antd';
import { EditOutlined, PlusOutlined, ReloadOutlined, UndoOutlined } from '@ant-design/icons';
import { usePreferences } from '../app/usePreferences';
import { useTaskResource } from '../hooks/useTaskResource';
import { api } from '../lib/api';
import { formatCurrencyAmount, historyNumber, historyDate, pnlClass } from '../lib/historyPresentation';
import './PositionHistory.css';

const issueLabels = {
  missing_entry_history: ['缺少建仓记录', 'Missing entry history'],
  incomplete_fees: ['手续费不完整', 'Incomplete fees'],
  fee_currency_conversion_required: ['部分费用无法换算', 'Fee conversion unavailable'],
  missing_execution_time: ['缺少准确成交时间', 'Execution time unavailable'],
  incomplete_fill_details: ['逐笔成交明细不完整', 'Incomplete fill details'],
  quantity_mismatch: ['持仓数量待核对', 'Quantity needs verification'],
  cost_basis_unavailable: ['成本依据不完整', 'Incomplete cost basis'],
  cost_calibration: ['含人工成本校准', 'Includes cost calibration'],
  foreign_activity: ['存在非本任务的仓位变化', 'Includes activity outside this task'],
  unknown_execution: ['成交方向或用途待核对', 'Execution purpose unconfirmed'],
  missing_pnl: ['成交盈亏缺失', 'Missing realized PnL'],
  history_incomplete: ['历史记录不完整', 'Incomplete history'],
  conflicting_evidence: ['成交证据不一致', 'Conflicting execution evidence'],
};

export function HistoryIssues({ issues = [], zh }) {
  return (
    issues.length > 0 && (
      <div className="history-issues">
        {issues.map((issue) => (
          <span key={issue}>{issueLabels[issue]?.[zh ? 0 : 1] || (zh ? '记录待核实' : 'Evidence unconfirmed')}</span>
        ))}
      </div>
    )
  );
}

export function Fees({ fees, zh }) {
  return Object.entries(fees || {}).length ? (
    Object.entries(fees).map(([currency, amount]) => (
      <span className="history-fee" key={currency}>
        {formatCurrencyAmount(amount, currency, { fee: true })} {currency}
      </span>
    ))
  ) : (
    <span>{zh ? '未记录' : 'Not recorded'}</span>
  );
}

const stateLabels = {
  open: ['持仓中', 'Open'],
  closed: ['已结束', 'Closed'],
  unconfirmed: ['待核实', 'Unconfirmed'],
};

const eventLabels = {
  entry: ['建仓', 'Entry'],
  add: ['加仓', 'Add'],
  reduce: ['减仓', 'Reduce'],
  close: ['清仓', 'Close'],
  exit: ['退出', 'Exit'],
  calibration: ['人工校准', 'Manual calibration'],
  unknown: ['待核实变化', 'Unconfirmed change'],
};

function sideClass(side) {
  const key = String(side || '').toUpperCase();
  if (key === 'LONG') return 'is-long';
  if (key === 'SHORT') return 'is-short';
  if (key === 'SPOT') return 'is-spot';
  return '';
}

function sideTagColor(side) {
  const key = String(side || '').toUpperCase();
  if (key === 'LONG') return 'green';
  if (key === 'SHORT') return 'red';
  if (key === 'SPOT') return 'cyan';
  return 'default';
}

function toLocalDateTimeInput(iso) {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function fromLocalDateTimeInput(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

function PositionTimeline({ configId, positionId, currency, refreshKey, zh }) {
  const { data, loading, error, retry } = useTaskResource(`/history/positions/${encodeURIComponent(positionId)}`, { config_id: configId }, refreshKey);
  return (
    <div className="position-timeline-wrap">
      {error && (
        <Alert
          type="warning"
          showIcon
          title={zh ? '持仓明细更新失败' : 'Unable to refresh details'}
          description={error}
          action={<Button onClick={retry}>{zh ? '重试' : 'Retry'}</Button>}
        />
      )}
      {loading && !data ? (
        <Skeleton active paragraph={{ rows: 3 }} />
      ) : data && (
        <ol className="position-timeline">
          {data.position.events.map((event) => (
            <li key={event.event_id}>
              <div className="timeline-heading">
                <strong>{eventLabels[event.kind]?.[zh ? 0 : 1] || event.kind}</strong>
                <time>{historyDate(event.timestamp, zh)}</time>
                {event.source === 'execution_fills_external' && (
                  <Tag color="orange">{zh ? '外部/未归属成交' : 'External / unattributed'}</Tag>
                )}
                {event.source === 'manual_position' && (
                  <Tag color="purple">{zh ? '手动补充' : 'Manual entry'}</Tag>
                )}
                {!event.is_fill && event.kind !== 'calibration' && <Tag>{zh ? '历史汇总' : 'Historical total'}</Tag>}
              </div>
              <div className="timeline-facts">
                <span>{zh ? '数量' : 'Quantity'}<b>{historyNumber(event.quantity, 8)}</b></span>
                <span>{zh ? '价格' : 'Price'}<b>{historyNumber(event.price, 8)}</b></span>
                <span>{zh ? '仓位变化' : 'Position change'}<b>{historyNumber(event.quantity_before, 8)} → {historyNumber(event.quantity_after, 8)}</b></span>
                {event.kind !== 'calibration' && (
                  <span>
                    {zh ? '已实现净盈亏' : 'Realized net PnL'}
                    <b className={pnlClass(event.realized_net_pnl)}>
                      {event.realized_net_pnl == null ? (zh ? '待核实' : 'Unconfirmed') : formatCurrencyAmount(event.realized_net_pnl, currency)}
                    </b>
                  </span>
                )}
              </div>
              <div className="timeline-fees">
                {zh ? '手续费：' : 'Fees: '}
                <Fees
                  fees={(event.fees || [])
                    .filter((f) => f.cost != null && f.currency)
                    .reduce((fees, fee) => ({ ...fees, [fee.currency]: (fees[fee.currency] || 0) + fee.cost }), {})}
                  zh={zh}
                />
              </div>
              <HistoryIssues issues={event.issues} zh={zh} />
              {(event.order_id || event.trade_id || event.reason) && (
                <details className="timeline-evidence">
                  <summary>{zh ? '成交身份与操作理由' : 'Execution identity & reason'}</summary>
                  {event.order_id && <p>{zh ? '订单' : 'Order'}: {event.order_id}</p>}
                  {event.trade_id && <p>{zh ? '成交' : 'Fill'}: {event.trade_id}</p>}
                  <p>{event.reason || (zh ? '历史未记录操作理由' : 'No reason recorded')}</p>
                </details>
              )}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function PositionEditorModal({ open, mode, item, symbols, configId, zh, onCancel, onSaved }) {
  const [form] = Form.useForm();
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    const defaultCurrency = item?.currency || 'USDT';
    const primaryFee = item?.fees_by_currency?.[defaultCurrency];
    form.setFieldsValue({
      symbol: item?.symbol || symbols?.[0] || 'BTC/USDT:USDT',
      side: item?.side || 'SHORT',
      status: item?.status || 'closed',
      opened_at_local: toLocalDateTimeInput(item?.opened_at),
      closed_at_local: toLocalDateTimeInput(item?.closed_at),
      entered_quantity: item?.entered_quantity ?? null,
      remaining_quantity: item?.remaining_quantity ?? 0,
      avg_entry_price: item?.avg_entry_price ?? null,
      avg_exit_price: item?.avg_exit_price ?? null,
      remaining_cost: item?.remaining_cost ?? null,
      realized_pnl_before_fees: item?.realized_pnl_before_fees ?? null,
      fee_amount: primaryFee ?? 0,
      fee_currency: defaultCurrency,
      realized_net_pnl: item?.realized_net_pnl ?? null,
      note: item?.manual_note || '',
    });
  }, [open, item, symbols, form]);

  const handleSubmit = async () => {
    try {
      const values = await form.validateFields();
      setSaving(true);
      const feeCurrency = String(values.fee_currency || item?.currency || 'USDT').trim().toUpperCase();
      const feesByCurrency = { ...(item?.fees_by_currency || {}) };
      if (values.fee_amount != null && Number.isFinite(Number(values.fee_amount))) {
        if (Number(values.fee_amount) === 0) {
          delete feesByCurrency[feeCurrency];
        } else {
          feesByCurrency[feeCurrency] = Number(values.fee_amount);
        }
      }
      const payload = {
        config_id: configId,
        symbol: values.symbol,
        side: values.side,
        status: values.status,
        opened_at: fromLocalDateTimeInput(values.opened_at_local),
        closed_at: fromLocalDateTimeInput(values.closed_at_local),
        entered_quantity: values.entered_quantity ?? null,
        remaining_quantity: values.remaining_quantity ?? (values.status === 'closed' ? 0 : null),
        avg_entry_price: values.avg_entry_price ?? null,
        avg_exit_price: values.avg_exit_price ?? null,
        remaining_cost: values.remaining_cost ?? null,
        realized_pnl_before_fees: values.realized_pnl_before_fees ?? null,
        fees_by_currency: feesByCurrency,
        realized_net_pnl: values.realized_net_pnl ?? null,
        currency: feeCurrency,
        note: values.note?.trim() || null,
      };
      if (mode === 'create') {
        await api.post('/history/positions', payload);
        message.success(zh ? '已补充持仓记录' : 'Manual position added');
      } else {
        await api.put(`/history/positions/${encodeURIComponent(item.position_id)}`, {
          ...payload,
          override_type: 'edit',
        });
        message.success(zh ? '已保存持仓修改' : 'Position override saved');
      }
      onSaved?.();
    } catch (err) {
      if (err?.errorFields) return;
      message.error(err?.message || (zh ? '保存失败' : 'Save failed'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      onCancel={onCancel}
      onOk={handleSubmit}
      confirmLoading={saving}
      title={mode === 'create' ? (zh ? '手动补充持仓记录' : 'Add manual position') : (zh ? '修改持仓历史' : 'Edit position history')}
      okText={zh ? '保存' : 'Save'}
      cancelText={zh ? '取消' : 'Cancel'}
      destroyOnClose
    >
      <Form form={form} layout="vertical" style={{ marginTop: 12 }}>
        <div className="position-editor-grid">
          <Form.Item name="symbol" label={zh ? '交易标的' : 'Symbol'} rules={[{ required: true }]}>
            {symbols?.length ? (
              <Select options={symbols.map((s) => ({ value: s, label: s }))} />
            ) : (
              <Input placeholder="ETH/USDT:USDT" />
            )}
          </Form.Item>
          <Form.Item name="side" label={zh ? '方向' : 'Side'} rules={[{ required: true }]}>
            <Select
              options={[
                { value: 'LONG', label: zh ? '多头' : 'Long' },
                { value: 'SHORT', label: zh ? '空头' : 'Short' },
                { value: 'SPOT', label: zh ? '现货' : 'Spot' },
              ]}
            />
          </Form.Item>
          <Form.Item name="status" label={zh ? '状态' : 'Status'} rules={[{ required: true }]}>
            <Select
              options={Object.entries(stateLabels).map(([value, labels]) => ({ value, label: labels[zh ? 0 : 1] }))}
            />
          </Form.Item>
          <Form.Item name="entered_quantity" label={zh ? '累计建仓数量' : 'Entered quantity'}>
            <InputNumber style={{ width: '100%' }} min={0} step={0.01} />
          </Form.Item>
          <Form.Item name="remaining_quantity" label={zh ? '剩余数量' : 'Remaining quantity'}>
            <InputNumber style={{ width: '100%' }} min={0} step={0.01} />
          </Form.Item>
          <Form.Item name="avg_entry_price" label={zh ? '建仓均价 / 成本价' : 'Avg entry / cost price'}>
            <InputNumber style={{ width: '100%' }} min={0} step={0.0001} />
          </Form.Item>
          <Form.Item name="avg_exit_price" label={zh ? '平仓 / 卖出均价' : 'Avg exit / sell price'}>
            <InputNumber style={{ width: '100%' }} min={0} step={0.0001} />
          </Form.Item>
          <Form.Item name="remaining_cost" label={zh ? '现货持仓成本 (USDT)' : 'Spot holding cost'}>
            <InputNumber style={{ width: '100%' }} min={0} step={0.01} />
          </Form.Item>
          <Form.Item name="opened_at_local" label={zh ? '开仓时间' : 'Opened at'}>
            <Input type="datetime-local" />
          </Form.Item>
          <Form.Item name="closed_at_local" label={zh ? '平仓时间' : 'Closed at'}>
            <Input type="datetime-local" />
          </Form.Item>
          <Form.Item name="realized_pnl_before_fees" label={zh ? '费前盈亏 (USDT)' : 'Gross PnL'}>
            <InputNumber style={{ width: '100%' }} step={0.01} />
          </Form.Item>
          <Form.Item name="fee_amount" label={zh ? '手续费金额' : 'Fee amount'}>
            <InputNumber style={{ width: '100%' }} step={0.0001} />
          </Form.Item>
          <Form.Item name="fee_currency" label={zh ? '手续费币种' : 'Fee currency'}>
            <Input placeholder="USDT" />
          </Form.Item>
          <Form.Item
            name="realized_net_pnl"
            label={zh ? '实际净盈亏（留空自动算）' : 'Net PnL (auto if blank)'}
          >
            <InputNumber style={{ width: '100%' }} step={0.01} />
          </Form.Item>
        </div>
        <Form.Item name="note" label={zh ? '修改备注' : 'Note'}>
          <Input.TextArea rows={2} placeholder={zh ? '例如：补录交易所手动平仓记录' : 'e.g. Manual close reconciliation'} />
        </Form.Item>
      </Form>
    </Modal>
  );
}

function PositionRow({ item, configId, refreshKey, zh, onEdit, onChanged }) {
  const [expanded, setExpanded] = useState(false);
  const [busyAction, setBusyAction] = useState(false);
  const days = item.holding_seconds == null ? null : item.holding_seconds / 86400;

  const handleRestore = async () => {
    try {
      setBusyAction(true);
      await api.delete(`/history/positions/${encodeURIComponent(item.position_id)}`, {
        params: { config_id: configId },
      });
      message.success(item.override_type === 'manual' ? (zh ? '已删除手动持仓' : 'Manual position deleted') : (zh ? '已恢复自动统计' : 'Restored automatic record'));
      onChanged?.();
    } catch (err) {
      message.error(err?.message || (zh ? '操作失败' : 'Action failed'));
    } finally {
      setBusyAction(false);
    }
  };

  const handleClaimFills = async () => {
    try {
      setBusyAction(true);
      const res = await api.post(`/history/positions/${encodeURIComponent(item.position_id)}/claim-fills`, null, {
        params: { config_id: configId },
      });
      message.success(zh ? `已归属 ${res.data?.claimed_count || 0} 笔成交到当前任务` : `Claimed ${res.data?.claimed_count || 0} fills`);
      onChanged?.();
    } catch (err) {
      message.error(err?.message || (zh ? '归属成交失败' : 'Failed to claim fills'));
    } finally {
      setBusyAction(false);
    }
  };

  return (
    <article className={`position-history-row ${sideClass(item.side)}`}>
      <div className="position-history-heading">
        <div>
          <strong>{item.symbol}</strong>
          <Tag color={sideTagColor(item.side)}>
            {({ LONG: zh ? '多头' : 'Long', SHORT: zh ? '空头' : 'Short', SPOT: zh ? '现货' : 'Spot' })[item.side] || (zh ? '方向待核实' : 'Unknown side')}
          </Tag>
          <Tag color={item.status === 'open' ? 'blue' : item.status === 'closed' ? 'default' : 'gold'}>
            {stateLabels[item.status]?.[zh ? 0 : 1]}
          </Tag>
          {item.manual_override && (
            <Tag color="purple">{zh ? '人工校准' : 'Manual'}</Tag>
          )}
        </div>
        <div className="position-net">
          <small>{zh ? '实际净盈亏' : 'Net PnL'}{item.status === 'open' && (zh ? ' · 未结束' : ' · ongoing')}</small>
          <strong className={pnlClass(item.realized_net_pnl)}>
            {item.realized_net_pnl == null ? (zh ? '待核实' : 'Unconfirmed') : formatCurrencyAmount(item.realized_net_pnl, item.currency)} <em>{item.currency}</em>
          </strong>
        </div>
      </div>
      <dl className="position-summary-grid">
        <div><dt>{zh ? '开始时间' : 'Opened'}</dt><dd>{historyDate(item.opened_at, zh)}</dd></div>
        <div><dt>{zh ? '结束时间' : 'Closed'}</dt><dd>{historyDate(item.closed_at, zh)}</dd></div>
        <div><dt>{zh ? '持仓时长' : 'Duration'}</dt><dd>{days == null ? '—' : days >= 1 ? `${historyNumber(days, 1)} ${zh ? '天' : 'days'}` : `${historyNumber(item.holding_seconds / 3600, 1)} ${zh ? '小时' : 'hours'}`}</dd></div>
        <div><dt>{zh ? '累计建仓 / 剩余' : 'Entered / remaining'}</dt><dd>{historyNumber(item.entered_quantity, 8)} / {historyNumber(item.remaining_quantity, 8)}</dd></div>
        <div>
          <dt>{String(item.side || '').toUpperCase() === 'SPOT' ? (zh ? '成本价 / 建仓均价' : 'Cost / Entry avg') : (zh ? '建仓均价' : 'Avg entry price')}</dt>
          <dd>{item.avg_entry_price != null ? `${historyNumber(item.avg_entry_price, 8)} ${item.currency}` : '—'}</dd>
        </div>
        <div>
          <dt>{String(item.side || '').toUpperCase() === 'SPOT' ? (zh ? '卖出均价' : 'Avg sell price') : (zh ? '平仓均价' : 'Avg exit price')}</dt>
          <dd>{item.avg_exit_price != null ? `${historyNumber(item.avg_exit_price, 8)} ${item.currency}` : '—'}</dd>
        </div>
        {String(item.side || '').toUpperCase() === 'SPOT' && (
          <div>
            <dt>{zh ? '持仓成本' : 'Holding cost'}</dt>
            <dd>{item.remaining_cost != null ? `${formatCurrencyAmount(item.remaining_cost, item.currency)} ${item.currency}` : '—'}</dd>
          </div>
        )}
        <div><dt>{zh ? '费前盈亏' : 'Gross PnL'}</dt><dd>{formatCurrencyAmount(item.realized_pnl_before_fees, item.currency)} {item.currency}</dd></div>
        <div><dt>{zh ? '已记录手续费' : 'Recorded fees'}</dt><dd><Fees fees={item.fees_by_currency} zh={zh} /></dd></div>
      </dl>
      {item.manual_note && (
        <p className="position-manual-note">{zh ? '人工备注：' : 'Note: '}{item.manual_note}</p>
      )}
      <div className="position-history-footer">
        <HistoryIssues issues={item.issues} zh={zh} />
        <Space size={8} wrap className="position-row-actions">
          {(item.unattributed_trade_ids || []).length > 0 && (
            <Popconfirm
              title={zh ? `确认将 ${item.unattributed_trade_ids.length} 笔未归属成交归入当前任务？` : `Claim ${item.unattributed_trade_ids.length} unattributed fills for this task?`}
              onConfirm={handleClaimFills}
            >
              <Button size="small" loading={busyAction}>
                {zh ? `归属未确认成交 (${item.unattributed_trade_ids.length})` : `Claim fills (${item.unattributed_trade_ids.length})`}
              </Button>
            </Popconfirm>
          )}
          <Button size="small" type="text" icon={<EditOutlined />} onClick={() => onEdit(item)}>
            {zh ? '编辑' : 'Edit'}
          </Button>
          {item.manual_override && (
            <Popconfirm
              title={item.override_type === 'manual' ? (zh ? '确认删除这条手动持仓？' : 'Delete this manual position?') : (zh ? '恢复为系统自动统计？' : 'Restore automatic calculation?')}
              onConfirm={handleRestore}
            >
              <Button size="small" type="text" icon={<UndoOutlined />} loading={busyAction}>
                {item.override_type === 'manual' ? (zh ? '删除' : 'Delete') : (zh ? '恢复自动' : 'Restore auto')}
              </Button>
            </Popconfirm>
          )}
          <Button type="link" aria-expanded={expanded} onClick={() => setExpanded((value) => !value)}>
            {expanded ? (zh ? '收起持仓过程' : 'Hide timeline') : (zh ? '查看持仓过程' : 'View timeline')}
          </Button>
        </Space>
      </div>
      {expanded && <PositionTimeline configId={configId} positionId={item.position_id} currency={item.currency} refreshKey={refreshKey} zh={zh} />}
    </article>
  );
}

export default function PositionHistory({ configId, refreshKey, onMutate }) {
  const { locale } = usePreferences();
  const zh = locale === 'zh';
  const [filters, setFilters] = useState({ page: 1 });
  const [editorState, setEditorState] = useState({ open: false, mode: 'edit', item: null });
  const { data, loading, error, retry } = useTaskResource('/history/positions', { config_id: configId, per_page: 20, ...filters }, refreshKey);
  const change = (values) => setFilters((previous) => ({ ...previous, ...values, page: 1 }));
  const handleChanged = () => {
    retry();
    onMutate?.();
  };

  return (
    <Card
      className="panel-card position-history"
      title={zh ? '持仓历史' : 'Position history'}
      extra={
        <Space size={4}>
          <Button
            size="small"
            icon={<PlusOutlined />}
            onClick={() => setEditorState({ open: true, mode: 'create', item: null })}
          >
            {zh ? '手动补充持仓' : 'Add position'}
          </Button>
          <Button type="text" icon={<ReloadOutlined />} loading={loading} onClick={retry} aria-label={zh ? '刷新持仓历史' : 'Refresh position history'} />
        </Space>
      }
    >
      <div className="position-history-toolbar">
        <p>{zh ? '从建仓到清仓，每次变化都有记录。' : 'Every recorded change, from entry to exit.'}</p>
        <div>
          <Select
            allowClear
            aria-label={zh ? '持仓标的' : 'Position symbol'}
            placeholder={zh ? '全部标的' : 'All symbols'}
            value={filters.symbol}
            onChange={(symbol) => change({ symbol })}
            options={(data?.symbols || []).map((symbol) => ({ value: symbol, label: symbol }))}
          />
          <Select
            allowClear
            aria-label={zh ? '持仓状态' : 'Position status'}
            placeholder={zh ? '全部状态' : 'All statuses'}
            value={filters.status}
            onChange={(status) => change({ status })}
            options={Object.entries(stateLabels).map(([value, labels]) => ({ value, label: labels[zh ? 0 : 1] }))}
          />
        </div>
      </div>
      {error && <Alert type="warning" showIcon title={zh ? '持仓历史更新失败' : 'History refresh failed'} description={error} style={{ marginBottom: 12 }} />}
      {data?.errors && Object.keys(data.errors).length > 0 && (
        <Alert type="warning" showIcon title={zh ? '部分标的记录不完整' : 'Some symbol records are incomplete'} description={Object.values(data.errors).join(' · ')} style={{ marginBottom: 12 }} />
      )}
      {loading && !data ? (
        <Skeleton active paragraph={{ rows: 4 }} />
      ) : data && (
        data.items.length ? (
          <div className="position-history-list">
            {data.items.map((item) => (
              <PositionRow
                key={item.position_id}
                item={item}
                configId={configId}
                refreshKey={`${refreshKey}:${data.as_of}`}
                zh={zh}
                onEdit={(target) => setEditorState({ open: true, mode: 'edit', item: target })}
                onChanged={handleChanged}
              />
            ))}
          </div>
        ) : (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={zh ? '此范围暂无已记录持仓' : 'No recorded positions in this range'} />
        )
      )}
      {data?.total > 20 && (
        <Pagination
          size="small"
          current={filters.page}
          total={data.total}
          pageSize={20}
          showSizeChanger={false}
          onChange={(page) => setFilters((previous) => ({ ...previous, page }))}
        />
      )}
      <p className="history-footnote">
        {zh ? '仅当前任务本地已归属记录。净盈亏包含交易手续费，不含资金费；现货买入费随卖出份额结算。' : 'Locally recorded task history. Net PnL includes trading fees, excludes funding; spot entry fees are allocated when sold.'}
        {data?.as_of && <> · {zh ? '更新于 ' : 'Updated '}{historyDate(data.as_of, zh)}</>}
      </p>
      <PositionEditorModal
        open={editorState.open}
        mode={editorState.mode}
        item={editorState.item}
        symbols={data?.symbols || []}
        configId={configId}
        zh={zh}
        onCancel={() => setEditorState({ open: false, mode: 'edit', item: null })}
        onSaved={() => {
          setEditorState({ open: false, mode: 'edit', item: null });
          handleChanged();
        }}
      />
    </Card>
  );
}
