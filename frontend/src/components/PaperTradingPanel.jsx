import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Empty,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd';
import {
  ApiOutlined,
  BankOutlined,
  CopyOutlined,
  DeleteOutlined,
  KeyOutlined,
  LineChartOutlined,
  LinkOutlined,
  PlusOutlined,
  ReloadOutlined,
  RobotOutlined,
  SettingOutlined,
  ToolOutlined,
} from '@ant-design/icons';
import { api } from '../lib/api';
import { useLatestRequest } from '../hooks/useLatestRequest';
import {
  PAPER_ACCOUNT_RULES,
  filterApplicableRecoveryActions,
  formatPaperAmount,
  paperAccountStatusMeta,
  paperActionLabel,
  paperFilterCount,
  paperRestrictionReasonLabel,
  paperValuationIncomplete,
  paperValuationReasons,
  paperValuationUnavailableLabel,
} from '../lib/paperDisplay';
import AuditDisclosure from './AuditDisclosure';
import McpToolCatalog from './McpToolCatalog';
import PaperAnalyticsPanel from './PaperAnalyticsPanel';
import PaperDataPanel from './PaperDataPanel';
import './PaperTradingPanel.css';

const { Text, Paragraph } = Typography;

function formatPercentHint(value) {
  if (value == null || !Number.isFinite(Number(value))) return '';
  return `${Number((Number(value) * 100).toPrecision(6))}%`;
}

export default function PaperTradingPanel({
  settings: initial,
  mcpSettings,
  connection,
  keys = [],
  tools = [],
  busy: mcpBusy = false,
  zh,
  onSettingsSaved,
  onCreateKey,
  onRevokeKey,
  onEnableMcp,
  onNavigateMcp,
  onCopy,
}) {
  const label = (cn, en) => (zh ? cn : en);
  const [activeTab, setActiveTab] = useState('overview');
  const [draft, setDraft] = useState(null);
  const settings = draft || initial;
  const [accounts, setAccounts] = useState([]);
  const [total, setTotal] = useState(null);
  const [pagination, setPagination] = useState(null);
  const [userId, setUserId] = useState('');
  const [namespace, setNamespace] = useState('qqbot');
  const page = pagination?.namespace === namespace && pagination?.userId === userId ? pagination.page : 1;
  const [editing, setEditing] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [revision, setRevision] = useState(0);
  const [selectedAccessKeyId, setSelectedAccessKeyId] = useState('');
  const [clearOpen, setClearOpen] = useState(false);
  const [clearScope, setClearScope] = useState('all');
  const [clearCallLogs, setClearCallLogs] = useState(false);
  const [clearConfirm, setClearConfirm] = useState('');
  const { begin, cancel } = useLatestRequest();
  const currentView = useRef(null);

  const load = useCallback(
    async (target = 1) => {
      const signal = begin();
      if (!signal) return;
      setLoading(true);
      try {
        const { data } = await api.get('/mcp/paper/accounts', {
          signal,
          params: {
            limit: 20,
            offset: (target - 1) * 20,
            ...(userId ? { user_id: userId } : {}),
            ...(namespace ? { namespace } : {}),
          },
        });
        if (signal?.aborted) return;
        setAccounts(data.items);
        setTotal(data.total);
        setPagination({ namespace, userId, page: target });
        setError('');
        return true;
      } catch (err) {
        if (!signal.aborted) {
          setError(err.message);
          return false;
        }
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [userId, namespace, begin],
  );

  useEffect(() => {
    let active = true;
    Promise.resolve().then(() => {
      if (active) load(1);
    });
    return () => {
      active = false;
      cancel();
    };
  }, [load, cancel]);

  useEffect(() => {
    currentView.current = () => load(page);
    return () => {
      currentView.current = null;
    };
  }, [load, page]);

  const mutate = async (action) => {
    setBusy(true);
    setError('');
    try {
      await action();
      await currentView.current?.();
      setRevision((v) => v + 1);
      return true;
    } catch (err) {
      setError(err.message);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const saveSettings = async () => {
    const submitted = settings;
    setBusy(true);
    setError('');
    try {
      const { data } = await api.put('/mcp/paper/settings', { ...submitted, exchange: 'binance' });
      onSettingsSaved(data.settings);
      setDraft((current) => (current === submitted ? null : current));
      await currentView.current?.();
      setRevision((v) => v + 1);
      message.success(label('模拟交易规则已保存', 'Paper trading settings saved'));
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const copy = async (value) => {
    if (onCopy) return onCopy(value);
    try {
      await navigator.clipboard.writeText(value);
      message.success(label('已复制', 'Copied'));
    } catch {
      message.error(label('复制失败，请手动选择文本复制。', 'Copy failed. Select the text and copy manually.'));
    }
  };

  const update = (field, value) => setDraft((current) => ({ ...(current || initial), [field]: value }));
  const edit = (field, value) => setEditing((v) => ({ ...v, [field]: value }));
  const path = (row) => `/mcp/paper/accounts/${encodeURIComponent(row.namespace)}/${encodeURIComponent(row.user_id)}`;
  const format = (v) => formatPaperAmount(v, zh);
  const number = (v) => <span className="paper-number">{format(v)}</span>;
  const moneyFields = {
    cash: label('账本现金 · USDT', 'Ledger cash · USDT'),
    debt: label('负债（仅本金）· USDT', 'Debt (principal) · USDT'),
  };

  const rateHints = {
    daily_interest_rate: settings
      ? label(`当前相当于每日 ${formatPercentHint(settings.daily_interest_rate)}`, `Equals ${formatPercentHint(settings.daily_interest_rate)} / day`)
      : '',
    fee_rate: settings
      ? label(`当前相当于每笔名义成交额 ${formatPercentHint(settings.fee_rate)}`, `Equals ${formatPercentHint(settings.fee_rate)} of notional per fill`)
      : '',
    maintenance_margin_rate: settings
      ? label(`当前相当于 ${formatPercentHint(settings.maintenance_margin_rate)}`, `Equals ${formatPercentHint(settings.maintenance_margin_rate)}`)
      : '',
  };

  const numericField = (field, title, min, max, step) => (
    <div className="form-field" key={field}>
      <label htmlFor={`paper-setting-${field}`}>{title}</label>
      <InputNumber
        id={`paper-setting-${field}`}
        min={min}
        max={max}
        step={step}
        precision={field === 'max_leverage' ? 0 : undefined}
        value={settings[field]}
        onChange={(v) => update(field, v ?? min)}
      />
      {rateHints[field] ? <span className="paper-field-hint">{rateHints[field]}</span> : null}
    </div>
  );

  const openEditor = (r) =>
    setEditing({
      namespace: r.namespace,
      user_id: r.user_id,
      name: r.name,
      cash: r.cash,
      debt: r.debt,
      leverage: r.leverage,
      markets: r.markets,
      enabled: r.enabled,
      leaderboard_visible: r.leaderboard_visible ?? true,
      notifications_enabled: r.notifications_enabled ?? true,
    });

  if (!settings) return null;

  const endpointUrl =
    connection?.url || (mcpSettings?.public_url ? `${String(mcpSettings.public_url).replace(/\/+$/, '')}/mcp` : '');
  const selectedAccessKey = keys.find((key) => key.id === selectedAccessKeyId) || keys[0] || null;
  const qqbotConfigJson = JSON.stringify(
    {
      mcpServers: {
        'crypto-agent-paper': {
          url: endpointUrl || 'https://your-domain.example.com/mcp',
          ...(selectedAccessKey ? { headers: { Authorization: `Bearer ${selectedAccessKey.secret}` } } : {}),
        },
      },
    },
    null,
    2,
  );

  const readinessIssues = [];
  if (mcpSettings && !mcpSettings.enabled) {
    readinessIssues.push({
      key: 'mcp-disabled',
      severity: 'warning',
      text: label('MCP 总开关未开启，外部 QQBot 无法接入模拟交易。', 'MCP is disabled. QQBot cannot connect.'),
      actionLabel: label('开启 MCP', 'Enable MCP'),
      actionType: 'primary',
      loading: mcpBusy,
      onAction: onEnableMcp,
    });
  }
  if (!initial?.enabled) {
    readinessIssues.push({
      key: 'paper-disabled',
      severity: 'warning',
      text: label('模拟交易服务当前已暂停。', 'Paper trading service is paused.'),
      actionLabel: label('前往设置', 'Settings'),
      onAction: () => setActiveTab('settings'),
    });
  }
  if (mcpSettings && (!mcpSettings.public_url || connection?.restart_required)) {
    readinessIssues.push({
      key: 'public-url',
      severity: 'info',
      text: connection?.restart_required
        ? label('服务公开地址已保存，需重启后端生效。', 'Public origin saved; restart backend to apply.')
        : label('服务公开地址尚未配置。', 'Public service origin is not configured.'),
      actionLabel: onNavigateMcp ? label('前往 MCP', 'MCP settings') : '',
      onAction: onNavigateMcp,
    });
  }
  if (mcpSettings && keys.length === 0) {
    readinessIssues.push({
      key: 'no-paper-key',
      severity: 'info',
      text: label('尚未创建 Paper API Key。', 'No Paper API key yet.'),
      actionLabel: label('创建 Key', 'Create key'),
      onAction: () => {
        setActiveTab('access');
        onCreateKey?.();
      },
    });
  }

  const hasBlockingIssue = readinessIssues.some((item) => item.severity === 'warning');
  const showScopeFilter = activeTab === 'overview' || activeTab === 'analytics' || activeTab === 'accounts';

  const handleClearAccounts = async () => {
    const targetNamespace = clearScope === 'namespace' ? (namespace || '').trim() || null : null;
    const ok = await mutate(async () => {
      const { data } = await api.post('/mcp/paper/accounts/clear', {
        confirm: clearConfirm.trim(),
        namespace: targetNamespace,
        clear_call_logs: clearCallLogs,
      });
      message.success(
        label(
          `已清空 ${data.cleared_accounts} 个模拟账户${data.rebuilt_bot_namespaces?.length ? `，并重建 ${data.rebuilt_bot_namespaces.length} 个 Bot 账户` : ''}`,
          `Cleared ${data.cleared_accounts} paper accounts`,
        ),
      );
    });
    if (ok) {
      setClearOpen(false);
      setClearConfirm('');
    }
  };

  const tabItems = [
    { key: 'overview', label: label('概览与明细', 'Overview & records') },
    {
      key: 'analytics',
      label: (
        <span className="paper-tab-label">
          <LineChartOutlined />
          {label('数据分析', 'Analytics')}
        </span>
      ),
    },
    {
      key: 'accounts',
      label: (
        <span className="paper-tab-label">
          {label('账户管理', 'Accounts')}
          {total != null ? <span className="paper-tab-count">{format(total)}</span> : null}
        </span>
      ),
    },
    {
      key: 'access',
      label: (
        <span className="paper-tab-label">
          {label('接入与密钥', 'Access & keys')}
          <span className="paper-tab-count">{keys.length}</span>
        </span>
      ),
    },
    {
      key: 'settings',
      label: (
        <span className="paper-tab-label">
          {label('规则设置', 'Rules & settings')}
          {draft ? <Tag color="orange" style={{ margin: 0 }}>{label('未保存', 'Unsaved')}</Tag> : null}
        </span>
      ),
    },
  ];

  const renderExpandedAccount = (r) => {
    const statusMeta = paperAccountStatusMeta(r, zh);
    const reasonText = paperRestrictionReasonLabel(r.restriction_reason, zh);
    const applicableRecovery = filterApplicableRecoveryActions(r);

    return (
      <div className="paper-account-detail">
        {/* Three-state structured guidance banner */}
        {statusMeta.status === 'restricted' ? (
          <div className="paper-state-banner paper-state-banner--restricted">
            <div className="paper-state-banner__head">
              <span className="paper-state-banner__title">
                {label('账户处于欠息受限态（未冻结持仓与资产）', 'Account restricted due to unpaid interest (positions not frozen)')}
              </span>
              <Space size={6} wrap>
                {reasonText ? <Tag color="orange">{reasonText}</Tag> : null}
                <Tag color="orange" className="tabular-num">
                  {label('未清欠息 ', 'Interest due ')}
                  {format(r.interest_due)} USDT
                </Tag>
              </Space>
            </div>
            {applicableRecovery.length > 0 ? (
              <div className="paper-recovery-chips">
                <span className="paper-cell-note">{label('可执行自救：', 'Recovery actions:')}</span>
                {applicableRecovery.map((code) => (
                  <span key={code} className="paper-recovery-chip">
                    {paperActionLabel(code, zh)}
                  </span>
                ))}
              </div>
            ) : null}
            <p className="paper-state-banner__note">
              {label(
                '所有资金流入自动先冲抵负现金与欠息，清零后自动恢复正常；撤单与还本金本身不会消除欠息；若清仓后无持仓/现货且净资产 ≤ 0 则转入破产态。已暂停新开/加仓、买入现货、借款、转出、追加保证金及入场挂单撮合。',
                'All cash inflows automatically offset negative cash and unpaid interest, restoring Active once cleared. Cancelling orders or repaying principal alone does not clear unpaid interest. Closing all holdings with net equity <= 0 transitions to Bankrupt. New risk entries, spot buys, borrowing, transfers out, and adding margin are paused.',
              )}
            </p>
          </div>
        ) : null}

        {statusMeta.status === 'bankrupt' ? (
          <div className="paper-state-banner paper-state-banner--bankrupt">
            <div className="paper-state-banner__head">
              <span className="paper-state-banner__title">{label('账户已破产', 'Account bankrupt')}</span>
              <Space size={6} wrap>
                {reasonText ? <Tag color="red">{reasonText}</Tag> : null}
                {typeof r.can_reset === 'boolean' ? (
                  <Tag color={r.can_reset ? 'red' : 'default'}>
                    {r.can_reset
                      ? label('本人可下海重置', 'Owner resettable')
                      : label('不可重置', 'Not resettable')}
                  </Tag>
                ) : null}
                {r.interest_due != null && Number(r.interest_due) > 0 ? (
                  <Tag color="orange" className="tabular-num">
                    {label('未清欠息 ', 'Interest due ')}
                    {format(r.interest_due)} USDT
                  </Tag>
                ) : null}
              </Space>
            </div>
            {applicableRecovery.length > 0 ? (
              <div className="paper-recovery-chips">
                <span className="paper-cell-note">{label('可用路径：', 'Available actions:')}</span>
                {applicableRecovery.map((code) => (
                  <span key={code} className="paper-recovery-chip">
                    {paperActionLabel(code, zh)}
                  </span>
                ))}
              </div>
            ) : null}
            <p className="paper-state-banner__note">
              {label(
                '1) 下海重置仅由本人在 QQBot / MCP 发起，后台不提供管理员一键重置。2) 若收到他人转账自动冲抵欠息至 0 且净资产 > 0，账户将自动恢复为正常状态。',
                '1) Reset must be initiated by the account owner via QQBot / MCP; no admin one-click reset is provided. 2) Receiving incoming funds that clear unpaid interest to 0 with positive net equity automatically restores Active status.',
              )}
            </p>
          </div>
        ) : null}

        {/* Strictly separated money & cycle facts */}
        <div className="paper-detail-facts">
          <div>
            <span>{label('账本现金', 'Ledger cash')}</span>
            <strong className={`paper-number${r.cash != null && Number(r.cash) < 0 ? ' paper-negative' : ''}`}>
              {format(r.cash)} <small>USDT</small>
            </strong>
          </div>
          <div>
            <Tooltip title={label('已计入负现金，不从净资产重复扣除、不计复利', 'Already included in negative cash; not deducted twice and does not compound')}>
              <span>{label('未清欠息', 'Interest due')}</span>
            </Tooltip>
            <strong className={`paper-number${r.interest_due != null && Number(r.interest_due) > 0 ? ' paper-warning' : ''}`}>
              {format(r.interest_due)} <small>USDT</small>
            </strong>
          </div>
          <div>
            <Tooltip title={label('挂单占用不参与零点判欠', 'Order reservations do not trigger midnight interest shortfall')}>
              <span>{label('挂单预留', 'Reserved cash')}</span>
            </Tooltip>
            <strong className="paper-number">
              {format(r.reserved_cash)} <small>USDT</small>
            </strong>
          </div>
          <div>
            <span>{label('本轮已付利息', 'Cycle interest paid')}</span>
            <strong className="paper-number">
              {format(r.interest_paid)} <small>USDT</small>
            </strong>
          </div>
          <div>
            <span>{label('已实现盈亏', 'Realized PnL')}</span>
            <strong className="paper-number">
              {format(r.realized_pnl)} <small>USDT</small>
            </strong>
          </div>
          <div>
            <span>{label('本轮手续费', 'Cycle fees')}</span>
            <strong className="paper-number">
              {format(r.fees)} <small>USDT</small>
            </strong>
          </div>
          <div>
            <span>{label('账户周期', 'Account epoch')}</span>
            <strong className="paper-number">{format(r.account_epoch)}</strong>
          </div>
        </div>

        {paperValuationIncomplete(r) && paperValuationReasons(r, zh).length > 0 ? (
          <Alert
            type="warning"
            showIcon
            title={paperValuationUnavailableLabel(zh)}
            description={paperValuationReasons(r, zh).join(' ')}
          />
        ) : null}

        {/* Advisory-only upcoming interest reminder (strictly separate from interest_due) */}
        {r.interest_reserve ? (
          <Alert
            type={Number(r.interest_reserve.shortfall || 0) > 0 ? 'warning' : 'info'}
            showIcon
            title={label('预计下次扣息提醒（仅提示，不与已欠利息相加）', 'Estimated upcoming interest reminder (advisory only)')}
            description={
              <Space wrap size={12} className="tabular-num">
                <span>
                  {label('预计所需现金：', 'Est. required: ')}
                  <strong>{format(r.interest_reserve.estimated_required_cash)} USDT</strong>
                </span>
                <span>
                  {label('预计下次扣息：', 'Est. next interest: ')}
                  <strong>{format(r.interest_reserve.estimated_next_interest)} USDT</strong>
                </span>
                <span>
                  {label('预计缺口：', 'Est. shortfall: ')}
                  <strong>{format(r.interest_reserve.shortfall)} USDT</strong>
                </span>
                {r.interest_reserve.message ? <span>{r.interest_reserve.message}</span> : null}
              </Space>
            }
          />
        ) : null}

        {paperFilterCount(r.filter) > 0 ? (
          <Alert
            type="info"
            showIcon
            title={label('历史资源已过滤，资金占用仍保留', 'Filtered history retains financial commitments')}
            description={`${label('预留现金：', 'Reserved cash: ')}${format(r.filter.retained_reserved_cash)} USDT · ${label('保证金：', 'Margin: ')}${format(r.filter.retained_margin)} USDT`}
          />
        ) : null}

        <div className="paper-account-holdings">
          {[...(r.positions || []).map((p) => ({ ...p, kind: 'swap' })), ...(r.spot || []).map((p) => ({ ...p, kind: 'spot' }))].map(
            (holding, index) => (
              <div
                className="paper-holding"
                key={holding.resource_id || holding.episode_id || [holding.exchange, holding.symbol, holding.side, index].join(':')}
              >
                <strong>{holding.symbol}</strong>
                <Tag style={{ margin: 0 }}>
                  {holding.kind === 'spot' ? label('现货', 'Spot') : label('永续', 'Perp')}
                  {holding.side ? ` · ${holding.side === 'LONG' ? label('多', 'Long') : label('空', 'Short')}` : ''}
                </Tag>
                <span>
                  {label('数量 ', 'Qty ')}
                  <b className="paper-number">{format(holding.amount)}</b>
                </span>
                <span>
                  {label('成本 ', 'Entry ')}
                  <b className="paper-number">{format(holding.entry_price)}</b>
                </span>
              </div>
            ),
          )}
          {!r.positions?.length && !r.spot?.length ? (
            <span className="paper-cell-note">{label('当前无可见持仓', 'No visible positions')}</span>
          ) : null}
        </div>

        <AuditDisclosure
          url={`${path(r)}/audit`}
          zh={zh}
          title={label('查看原始账本审计（含已过滤历史）', 'Original ledger audit (including filtered history)')}
          views={false}
        />
      </div>
    );
  };

  return (
    <div className="paper-workspace">
      {/* Clean single-line header (replaces heavy gradient paper-hero) */}
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div className="page-header__main">
          <h2 className="page-header__title">{label('模拟盘', 'Paper Trading')}</h2>
          <div className="paper-header-tags">
            <Tag color={initial?.enabled ? 'green' : 'default'} style={{ margin: 0 }}>
              {initial?.enabled ? label('模拟服务开', 'Service ON') : label('模拟服务关', 'Service OFF')}
            </Tag>
            {mcpSettings ? (
              <Tag color={mcpSettings.enabled ? 'blue' : 'orange'} style={{ margin: 0 }}>
                {mcpSettings.enabled ? label('MCP 开', 'MCP ON') : label('MCP 关', 'MCP OFF')}
              </Tag>
            ) : null}
          </div>
        </div>
        <div className="page-header__actions">
          <Button
            type="primary"
            size="small"
            icon={<KeyOutlined />}
            onClick={() => {
              setActiveTab('access');
              onCreateKey?.();
            }}
          >
            {label('创建 Paper Key', 'Create Paper Key')}
          </Button>
        </div>
      </div>

      {error ? <Alert type="error" showIcon title={error} /> : null}

      {readinessIssues.length > 0 ? (
        <Alert
          type={hasBlockingIssue ? 'warning' : 'info'}
          showIcon
          title={
            hasBlockingIssue
              ? label('QQBot 模拟盘接入存在阻塞项', 'QQBot paper access needs attention')
              : label('接入提示', 'Access checklist')
          }
          description={
            <div className="paper-readiness-list">
              {readinessIssues.map((item) => (
                <div key={item.key} className="paper-readiness-item">
                  <span>{item.text}</span>
                  {item.actionLabel && item.onAction ? (
                    <Button
                      size="small"
                      type={item.actionType || 'default'}
                      loading={Boolean(item.loading)}
                      onClick={item.onAction}
                    >
                      {item.actionLabel}
                    </Button>
                  ) : null}
                </div>
              ))}
            </div>
          }
        />
      ) : null}

      <Tabs activeKey={activeTab} onChange={setActiveTab} items={tabItems} />

      {showScopeFilter ? (
        <div className="paper-filter-bar">
          <Input
            size="small"
            id="paper-namespace"
            aria-label={label('账户命名空间', 'Account namespace')}
            placeholder={label('命名空间（默认 qqbot）', 'Namespace')}
            value={namespace}
            onChange={(e) => setNamespace(e.target.value)}
            allowClear
          />
          <Input
            size="small"
            className="paper-filter-user"
            id="paper-user"
            aria-label={label('用户 ID', 'User ID')}
            placeholder={label('用户 ID（留空查看全部）', 'User ID (all if empty)')}
            value={userId}
            onChange={(e) => setUserId(e.target.value)}
            allowClear
          />
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={loading}
            onClick={async () => {
              if ((await load(1)) !== undefined) setRevision((v) => v + 1);
            }}
          >
            {label('刷新', 'Refresh')}
          </Button>
        </div>
      ) : null}

      <div role="tabpanel" hidden={activeTab !== 'overview'}>
        <PaperDataPanel
          namespace={namespace}
          userId={userId}
          revision={revision}
          zh={zh}
          maxLeverage={initial.max_leverage}
          onChanged={() => currentView.current?.()}
        />
      </div>

      <div role="tabpanel" hidden={activeTab !== 'analytics'}>
        <PaperAnalyticsPanel
          namespace={namespace}
          userId={userId}
          revision={revision}
          zh={zh}
          onSelectAccount={(ns, uid) => {
            setNamespace(ns);
            setUserId(uid);
          }}
          onClearUserFilter={() => setUserId('')}
        />
      </div>

      <div role="tabpanel" hidden={activeTab !== 'accounts'}>
        <section className="paper-accounts-section">
          <div className="paper-section-heading">
            <h3>
              {label('账户管理', 'Accounts')}
              <Tag style={{ margin: 0 }}>{format(total)}</Tag>
            </h3>
            <Space wrap size={8}>
              <Button
                size="small"
                icon={<PlusOutlined />}
                disabled={!namespace || !userId}
                loading={busy}
                onClick={() => mutate(() => api.post(path({ namespace, user_id: userId })))}
              >
                {label('按筛选 ID 开户', 'Create by ID')}
              </Button>
              <Button
                size="small"
                danger
                icon={<DeleteOutlined />}
                loading={busy}
                onClick={() => {
                  setClearScope('all');
                  setClearCallLogs(false);
                  setClearConfirm('');
                  setClearOpen(true);
                }}
              >
                {label('清空模拟账户', 'Clear accounts')}
              </Button>
            </Space>
          </div>

          <Card size="small" className="panel-card paper-records-card">
            <Table
              size="small"
              loading={loading}
              rowKey={(row) => `${row.namespace}:${row.user_id}`}
              dataSource={accounts}
              scroll={{ x: 1180 }}
              locale={{
                emptyText: (
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description={label('当前范围暂无账户；填写命名空间和用户 ID 可开户。', 'No matching accounts.')}
                  />
                ),
              }}
              pagination={{
                current: page,
                pageSize: 20,
                total: total ?? undefined,
                hideOnSinglePage: true,
                showSizeChanger: false,
                onChange: (target) => load(target),
              }}
              columns={[
                {
                  title: label('账户', 'Account'),
                  dataIndex: 'user_id',
                  width: 195,
                  render: (v, r) => (
                    <div className="paper-cell-stack">
                      <strong>
                        {r.name || v}
                        {r.account_type === 'bot' ? <Tag color="blue" style={{ marginInlineStart: 6 }}>Bot</Tag> : null}
                      </strong>
                      <span className="paper-cell-note">
                        {v} · {r.namespace}
                      </span>
                    </div>
                  ),
                },
                {
                  title: label('状态', 'Status'),
                  width: 150,
                  render: (_, r) => {
                    const meta = paperAccountStatusMeta(r, zh);
                    return (
                      <div className="paper-cell-stack">
                        <span className={`paper-status-pill paper-status-pill--${meta.tone}`}>{meta.label}</span>
                        {r.interest_due != null && Number(r.interest_due) > 0 ? (
                          <Tooltip title={label('已计入负现金，不从净资产重复扣除、不计复利', 'Already included in negative cash; does not compound')}>
                            <span className="paper-cell-note paper-warning tabular-num">
                              {label('欠息 ', 'Due ')}
                              {format(r.interest_due)} USDT
                            </span>
                          </Tooltip>
                        ) : null}
                        {!r.enabled ? <span className="paper-cell-note">{label('交易暂停', 'Paused')}</span> : null}
                        <span className="paper-cell-note">
                          {label('下海 ', 'Resets ')}
                          {format(r.reset_count)}
                        </span>
                      </div>
                    );
                  },
                },
                {
                  title: label('账本现金', 'Ledger cash'),
                  dataIndex: 'cash',
                  align: 'right',
                  render: (v) => {
                    const isNeg = v != null && Number(v) < 0;
                    return (
                      <div className="paper-cell-stack paper-align-right">
                        <span className={`paper-number${isNeg ? ' paper-negative' : ''}`}>{format(v)}</span>
                        {isNeg ? <span className="paper-cell-note paper-negative">{label('负现金', 'Negative')}</span> : null}
                      </div>
                    );
                  },
                },
                { title: label('可用现金', 'Available'), dataIndex: 'available_cash', render: number, align: 'right' },
                { title: label('保证金', 'Margin'), dataIndex: 'used_margin', render: number, align: 'right' },
                { title: label('本金负债', 'Debt'), dataIndex: 'debt', render: number, align: 'right' },
                {
                  title: label('净资产', 'Net equity'),
                  dataIndex: 'net_equity',
                  align: 'right',
                  sorter: (a, b) => (a.net_equity ?? -Infinity) - (b.net_equity ?? -Infinity),
                  render: (v, r) => {
                    const incomplete = paperValuationIncomplete(r) || v == null;
                    return (
                      <div className="paper-cell-stack paper-align-right">
                        <strong className={`paper-number${v != null && Number(v) < 0 ? ' paper-negative' : ''}`}>
                          {format(v)}
                        </strong>
                        {incomplete ? (
                          <Tooltip title={paperValuationReasons(r, zh).join(' ') || undefined}>
                            <Tag color="orange" style={{ margin: 0 }}>
                              {paperValuationUnavailableLabel(zh)}
                            </Tag>
                          </Tooltip>
                        ) : null}
                      </div>
                    );
                  },
                },
                {
                  title: label('本轮总盈亏', 'Cycle PnL'),
                  dataIndex: 'performance_pnl',
                  align: 'right',
                  sorter: (a, b) => (a.performance_pnl ?? -Infinity) - (b.performance_pnl ?? -Infinity),
                  render: (v) => (
                    <span
                      className={`paper-number${v != null && Number(v) > 0 ? ' paper-positive' : v != null && Number(v) < 0 ? ' paper-negative' : ''}`}
                    >
                      {v == null ? '—' : `${Number(v) > 0 ? '+' : Number(v) < 0 ? '-' : ''}${format(Math.abs(Number(v)))}`}
                    </span>
                  ),
                },
                {
                  title: label('收益率', 'Return'),
                  dataIndex: 'return_pct',
                  align: 'right',
                  sorter: (a, b) => (a.return_pct ?? -Infinity) - (b.return_pct ?? -Infinity),
                  render: (v) => (
                    <span
                      className={`paper-number${v != null && Number(v) > 0 ? ' paper-positive' : v != null && Number(v) < 0 ? ' paper-negative' : ''}`}
                    >
                      {v == null
                        ? '—'
                        : `${Number(v) > 0 ? '+' : ''}${Number(v).toLocaleString(zh ? 'zh-CN' : 'en-US', { maximumFractionDigits: 2 })}%`}
                    </span>
                  ),
                },
                {
                  title: label('默认杠杆 / 市场', 'Lev / Markets'),
                  width: 135,
                  render: (_, r) => (
                    <div className="paper-cell-stack">
                      <span className="paper-number">{r.leverage != null ? `${format(r.leverage)}×` : '—'}</span>
                      <span className="paper-cell-note">
                        {r.markets?.map((v) => (v === 'spot' ? label('现货', 'Spot') : v === 'swap' ? label('永续', 'Perp') : v)).join(' · ') || '—'}
                      </span>
                      {paperFilterCount(r.filter) > 0 ? (
                        <Tag style={{ margin: 0 }}>
                          {label('过滤 ', 'Filtered ')}
                          {paperFilterCount(r.filter)}
                        </Tag>
                      ) : null}
                    </div>
                  ),
                },
                {
                  title: label('操作', 'Actions'),
                  width: 130,
                  render: (_, r) => (
                    <Space size={4}>
                      <Button size="small" onClick={() => openEditor(r)}>
                        {label('调整', 'Adjust')}
                      </Button>
                      <Button
                        size="small"
                        type="link"
                        onClick={() => {
                          setNamespace(r.namespace);
                          setUserId(r.user_id);
                          setActiveTab('analytics');
                        }}
                      >
                        {label('看分析', 'Analytics')}
                      </Button>
                    </Space>
                  ),
                },
              ]}
              expandable={{ expandedRowRender: renderExpandedAccount }}
            />
          </Card>
        </section>
      </div>

      {activeTab === 'access' ? (
        <div role="tabpanel" className="paper-access-stack">
          <Card
            size="small"
            className="panel-card"
            title={
              <Space>
                <LinkOutlined />
                <span>{label('QQBot MCP 接入配置', 'QQBot MCP connection')}</span>
              </Space>
            }
            extra={
              onNavigateMcp ? (
                <Button size="small" icon={<ApiOutlined />} onClick={onNavigateMcp}>
                  {label('前往 MCP 总设置', 'Open MCP settings')}
                </Button>
              ) : null
            }
          >
            <div className="paper-access-grid">
              <div className="settings-stack">
                <div className="form-field">
                  <label htmlFor="paper-mcp-endpoint">{label('MCP 服务器地址', 'MCP server URL')}</label>
                  <Space.Compact style={{ width: '100%' }}>
                    <Input id="paper-mcp-endpoint" value={endpointUrl} readOnly placeholder={label('尚未配置公开地址', 'Not configured')} />
                    <Button icon={<CopyOutlined />} disabled={!endpointUrl} onClick={() => copy(endpointUrl)}>
                      {label('复制', 'Copy')}
                    </Button>
                  </Space.Compact>
                </div>
                <div className="form-field">
                  <label htmlFor="paper-access-key-select">{label('选择 Paper Key', 'Paper key for JSON')}</label>
                  <Select
                    id="paper-access-key-select"
                    allowClear
                    value={selectedAccessKey?.id || undefined}
                    onChange={(value) => setSelectedAccessKeyId(value || '')}
                    options={keys.map((key) => ({ value: key.id, label: `${key.name} (${key.paper_namespace})` }))}
                    placeholder={label('先创建 Paper Key', 'Create a Paper key first')}
                  />
                </div>
                <Paragraph type="secondary" style={{ margin: 0, fontSize: 12 }}>
                  {label(
                    'QQBot 只需使用 Paper Key（与真实交易账户完全隔离），并从可信消息事件传入用户 ID。',
                    'QQBot uses a Paper key isolated from live exchange accounts and supplies user IDs from trusted events.',
                  )}
                </Paragraph>
              </div>
              <div>
                <div className="paper-code-header">
                  <Text strong>{label('QQBot 客户端配置 JSON', 'QQBot MCP JSON')}</Text>
                  <Button size="small" icon={<CopyOutlined />} onClick={() => copy(qqbotConfigJson)}>
                    {label('复制配置', 'Copy JSON')}
                  </Button>
                </div>
                <pre className="paper-code-preview">{qqbotConfigJson}</pre>
              </div>
            </div>
          </Card>

          <Card
            size="small"
            className="panel-card"
            title={
              <Space>
                <KeyOutlined />
                <span>Paper API Keys</span>
              </Space>
            }
            extra={
              <Button size="small" type="primary" icon={<PlusOutlined />} onClick={() => onCreateKey?.()}>
                {label('创建 Paper Key', 'Create key')}
              </Button>
            }
          >
            <div className="settings-stack">
              {keys.map((key) => (
                <div key={key.id} style={{ display: 'grid', gap: 8, paddingBottom: 10, borderBottom: '1px solid var(--border-subtle)' }}>
                  <Space wrap size={6}>
                    <Text strong>{key.name}</Text>
                    <Tag color="blue">Paper</Tag>
                    <Tag>{key.paper_namespace}</Tag>
                    {(key.scopes || []).map((scope) => (
                      <Tag key={scope}>{scope}</Tag>
                    ))}
                    {onRevokeKey ? (
                      <Popconfirm
                        title={label('撤销并删除此 Paper Key？', 'Revoke and delete this Paper key?')}
                        onConfirm={() => onRevokeKey(key.id)}
                      >
                        <Button size="small" danger type="text">
                          {label('撤销', 'Revoke')}
                        </Button>
                      </Popconfirm>
                    ) : null}
                  </Space>
                  <Space.Compact style={{ width: '100%' }}>
                    <Input size="small" value={key.secret} readOnly />
                    <Button size="small" icon={<CopyOutlined />} onClick={() => copy(key.secret)} />
                  </Space.Compact>
                </div>
              ))}
              {!keys.length ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={label('尚未创建 Paper Key。', 'No Paper keys yet.')} />
              ) : null}
            </div>
          </Card>

          <Card
            size="small"
            className="panel-card"
            title={
              <Space>
                <ToolOutlined />
                <span>{label('可用工具', 'Available tools')}</span>
              </Space>
            }
          >
            <McpToolCatalog tools={tools} zh={zh} />
          </Card>
        </div>
      ) : null}

      {activeTab === 'settings' ? (
        <div role="tabpanel">
          <Card
            size="small"
            className="panel-card"
            title={
              <Space size={8}>
                <SettingOutlined />
                <span>{label('交易与银行设置', 'Trading & bank settings')}</span>
                {draft ? <Tag color="orange">{label('有未保存修改', 'Unsaved')}</Tag> : null}
              </Space>
            }
          >
            <div className="paper-settings-groups">
              <section>
                <h4>
                  <RobotOutlined />
                  {label('服务与机器人', 'Service & bot')}
                </h4>
                <div className="settings-form-grid">
                  <div className="form-field">
                    <label>{label('启用模拟交易', 'Enable paper trading')}</label>
                    <Switch
                      aria-label={label('启用模拟交易', 'Enable paper trading')}
                      checked={settings.enabled}
                      onChange={(v) => update('enabled', v)}
                    />
                  </div>
                  <div className="form-field">
                    <label>{label('真实公开行情', 'Public market source')}</label>
                    <Text>Binance · USDT</Text>
                  </div>
                  <div className="form-field">
                    <label htmlFor="paper-bot-id">{label('Bot 账户 ID', 'Bot account ID')}</label>
                    <Input id="paper-bot-id" value={settings.bot_user_id} onChange={(e) => update('bot_user_id', e.target.value)} />
                  </div>
                  <div className="form-field">
                    <label htmlFor="paper-bot-name">{label('Bot 默认名称', 'Default bot name')}</label>
                    <Input id="paper-bot-name" value={settings.bot_name} onChange={(e) => update('bot_name', e.target.value)} />
                  </div>
                  {numericField('initial_balance', label('开户 / 重置资金 · USDT', 'Creation / reset cash · USDT'), 0, 1e12, 100)}
                </div>
              </section>

              <section>
                <h4>
                  <BankOutlined />
                  {label('银行、计息与状态规则', 'Bank, interest & account rules')}
                </h4>
                <div className="settings-form-grid">
                  <div className="form-field">
                    <label>{label('允许新增借款', 'Allow new loans')}</label>
                    <Switch
                      aria-label={label('允许新增借款', 'Allow new loans')}
                      checked={settings.bank_enabled}
                      onChange={(v) => update('bank_enabled', v)}
                    />
                  </div>
                  {numericField('daily_interest_rate', label('日利率（0.01 = 1%）', 'Daily rate (0.01 = 1%)'), 0, undefined, 0.0001)}
                  {numericField('loan_limit', label('统一借款上限 · USDT', 'Loan limit · USDT'), 0, 1e12, 100)}
                </div>
                <Alert
                  type="info"
                  showIcon
                  title={label('计息、受限与破产规则说明', 'Interest, restriction & bankruptcy rules')}
                  description={zh ? PAPER_ACCOUNT_RULES.zh : PAPER_ACCOUNT_RULES.en}
                />
              </section>

              <section>
                <h4>
                  <SettingOutlined />
                  {label('交易规则', 'Trading rules')}
                </h4>
                <div className="settings-form-grid">
                  {numericField('max_leverage', label('杠杆上限', 'Leverage cap'), 1, 125, 1)}
                  {numericField('fee_rate', label('手续费比例（0.001 = 0.1%）', 'Fee rate (0.001 = 0.1%)'), 0, 0.01, 0.0001)}
                  {numericField('maintenance_margin_rate', label('维持保证金比例（0.005 = 0.5%）', 'Maintenance rate'), 0.000001, 0.1, 0.001)}
                </div>
                {(() => {
                  const feeRate = Number(settings.fee_rate ?? 0);
                  const notional20x = 1000 * 20;
                  const openFee20x = notional20x * feeRate;
                  const marginInside = 1000 / (1 + 20 * feeRate);
                  const feeInside = 1000 - marginInside;
                  return (
                    <div className="paper-fee-example">
                      <div>
                        <strong>{label('手续费扣除说明：', 'Fee calculation: ')}</strong>
                        {label(
                          '手续费 = 名义成交金额 × 手续费比例。按 margin_amount 或现货买入 quote_amount 下单时，开仓手续费内扣；按 amount 或合约 quote_amount 下单时另扣。',
                          'Fee = notional × fee rate. Sizing with margin_amount or spot buy quote_amount deducts entry fee inside the budget; sizing by amount or swap quote_amount charges separately.',
                        )}
                      </div>
                      <div>
                        {label(
                          `示例（${formatPercentHint(feeRate)}）：1,000 USDT · 20× 做多合约时，margin_amount=1000 拆分为 ${format(marginInside)} USDT 保证金 + ${format(feeInside)} USDT 手续费（quote_amount=20000 另扣总计约 ${format(1000 + openFee20x)} USDT）。`,
                          `Example (${formatPercentHint(feeRate)}): 1,000 USDT at 20× swap splits margin_amount=1000 into ${format(marginInside)} USDT margin + ${format(feeInside)} USDT fee.`,
                        )}
                      </div>
                    </div>
                  );
                })()}
              </section>
            </div>

            <div className="paper-settings-save">
              <span>{label('设置保存后生效；开户资金仅用于新账户与本人下海重置。', 'Saved settings apply going forward; initial cash is used for creation and owner resets.')}</span>
              <Button type="primary" loading={busy} onClick={saveSettings}>
                {label('保存设置', 'Save settings')}
              </Button>
            </div>
          </Card>
        </div>
      ) : null}

      <Modal
        open={Boolean(editing)}
        title={label('调整模拟账户 · ', 'Adjust paper account · ') + (editing?.user_id || '')}
        onCancel={() => setEditing(null)}
        confirmLoading={busy}
        okButtonProps={{ disabled: !editing?.markets?.length }}
        onOk={async () => {
          const { namespace: ns, user_id: id, ...payload } = editing;
          if (await mutate(() => api.patch(path({ namespace: ns, user_id: id }), payload))) setEditing(null);
        }}
      >
        {editing ? (
          <div className="settings-form-grid">
            {error ? (
              <div className="settings-full-width">
                <Alert type="error" title={error} />
              </div>
            ) : null}
            <div className="form-field">
              <label>{label('名称', 'Name')}</label>
              <Input value={editing.name} onChange={(e) => edit('name', e.target.value)} />
            </div>
            {Object.entries(moneyFields).map(([field, title]) => (
              <div className="form-field" key={field}>
                <label>{title}</label>
                <InputNumber
                  aria-label={field}
                  min={field === 'cash' ? -1e12 : 0}
                  max={1e12}
                  value={editing[field]}
                  onChange={(v) => edit(field, v ?? 0)}
                />
              </div>
            ))}
            <div className="form-field">
              <label>{label('后续开仓杠杆', 'Default leverage')}</label>
              <InputNumber min={1} max={settings.max_leverage} precision={0} value={editing.leverage} onChange={(v) => edit('leverage', v ?? 1)} />
            </div>
            <div className="form-field">
              <label>{label('启用账户', 'Enable account')}</label>
              <Switch checked={editing.enabled} onChange={(v) => edit('enabled', v)} />
            </div>
            <div className="form-field">
              <label>{label('参与排行榜', 'Leaderboard')}</label>
              <Switch checked={editing.leaderboard_visible} onChange={(v) => edit('leaderboard_visible', v)} />
            </div>
            <div className="form-field">
              <label>{label('成交与爆仓提醒', 'Notifications')}</label>
              <Switch checked={editing.notifications_enabled} onChange={(v) => edit('notifications_enabled', v)} />
            </div>
            <div className="form-field">
              <label>{label('允许市场', 'Allowed markets')}</label>
              <Checkbox.Group
                value={editing.markets}
                options={[
                  { value: 'spot', label: label('现货', 'Spot') },
                  { value: 'swap', label: label('合约', 'Perpetual') },
                ]}
                onChange={(v) => edit('markets', v)}
              />
            </div>
          </div>
        ) : null}
      </Modal>

      <Modal
        open={clearOpen}
        title={label('清空模拟盘账户', 'Clear paper accounts')}
        onCancel={() => {
          setClearOpen(false);
          setClearConfirm('');
        }}
        okText={label('确认清空', 'Confirm clear')}
        okButtonProps={{ danger: true, disabled: clearConfirm.trim() !== 'CLEAR' }}
        confirmLoading={busy}
        onOk={handleClearAccounts}
      >
        <div className="paper-clear-modal">
          <Alert
            type="warning"
            showIcon
            title={label('此操作将删除所选范围内的所有账户、持仓、委托、成交历史与统计数据', 'Removes all accounts, positions, orders, events and stats in scope')}
            description={label(
              '模拟交易规则设置与 Paper Key 会保留；活跃 Paper Key 对应的 Bot 默认账户将自动按当前开户资金重建。',
              'Rules and Paper Keys are preserved; Bot accounts will be rebuilt with current initial cash.',
            )}
          />
          <div className="form-field">
            <label>{label('清空范围', 'Clear scope')}</label>
            <Select
              value={clearScope}
              onChange={setClearScope}
              options={[
                { value: 'all', label: label('全部命名空间', 'All namespaces') },
                ...(namespace ? [{ value: 'namespace', label: label(`仅当前命名空间 (${namespace})`, `Current namespace (${namespace})`) }] : []),
              ]}
            />
          </div>
          <Checkbox checked={clearCallLogs} onChange={(e) => setClearCallLogs(e.target.checked)}>
            {label('同时清空 MCP 工具调用统计日志', 'Also clear MCP tool call logs')}
          </Checkbox>
          <div className="form-field">
            <label>{label('请输入 CLEAR 确认执行', 'Type CLEAR to confirm')}</label>
            <Input
              aria-label={label('清空确认词', 'Clear confirmation')}
              placeholder="CLEAR"
              value={clearConfirm}
              onChange={(e) => setClearConfirm(e.target.value)}
            />
          </div>
        </div>
      </Modal>
    </div>
  );
}
