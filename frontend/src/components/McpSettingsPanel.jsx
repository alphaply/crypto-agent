import React, { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Collapse,
  Empty,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import { ApiOutlined, CopyOutlined, KeyOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { api } from '../lib/api';
import { useLatestRequest } from '../hooks/useLatestRequest';
import { usePreferences } from '../app/usePreferences';
import McpSymbolPicker from './McpSymbolPicker';
import PositionManagementFields from './PositionManagementFields';
import { managementError } from '../lib/positionManagement';
import McpConnectionSetup from './McpConnectionSetup';
import McpToolCatalog from './McpToolCatalog';
import { mcpSuggestedOrigin } from '../lib/mcpConnection';
import { mcpProfileDraft, mcpProfilePayload } from '../lib/mcpSymbols';

const PaperTradingPanel = lazy(() => import('./PaperTradingPanel'));

const { Text, Paragraph } = Typography;
const blankProfile = () => ({
  profile_id: `connection-${Date.now()}`,
  name: '',
  exchange_profile_id: '',
  market_type: 'swap',
  symbol_scope: 'selected',
  symbols: [],
  enabled: true,
  max_leverage: 5,
  leverage: 1,
  exit_mode: 'attached_required',
  spot_allowance: 100,
  position_management_policy: 'visible_first_claim',
  management_scopes: [],
});

export default function McpSettingsPanel({ profiles: exchangeProfiles = [], section = 'mcp', onNavigateTab }) {
  const { locale } = usePreferences();
  const zh = locale === 'zh';
  const label = (cn, en) => (zh ? cn : en);
  const [data, setData] = useState(null);
  const [settingsDraft, setSettingsDraft] = useState(null);
  const settings = settingsDraft || data?.settings;
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState(null);
  const [newProfile, setNewProfile] = useState(false);
  const [keyDraft, setKeyDraft] = useState(null);
  const [selectedKey, setSelectedKey] = useState('');

  const { begin, cancel } = useLatestRequest();
  const paperSettingsVersion = useRef(0);
  const load = useCallback(async () => {
    const signal = begin();
    if (!signal) return;
    const paperVersion = paperSettingsVersion.current;
    try {
      const { data: next } = await api.get('/mcp', { signal });
      if (signal.aborted) return;
      setData((current) =>
        paperVersion === paperSettingsVersion.current ? next : { ...next, paper_settings: current.paper_settings },
      );
      setSelectedKey((current) => (next.keys?.some((key) => key.id === current && !key.revoked) ? current : ''));
      setError('');
    } catch (err) {
      if (!signal.aborted) setError(err.message);
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, [begin]);

  useEffect(() => {
    let active = true;
    Promise.resolve().then(() => {
      if (active) load();
    });
    return () => {
      active = false;
      cancel();
    };
  }, [load, cancel]);

  const mutate = async (action) => {
    setBusy(true);
    try {
      await action();
      await load();
      return true;
    } catch (err) {
      setError(err.message);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const acceptPaperSettings = (saved) => {
    paperSettingsVersion.current += 1;
    setData((current) => ({ ...current, paper_settings: saved }));
  };

  const saveSettings = async (submitted = settings) => {
    const original = settings;
    const ok = await mutate(async () => {
      const { data: saved } = await api.put('/mcp/settings', submitted);
      setData((current) => ({ ...current, settings: saved.settings }));
      setSettingsDraft((current) => (current === original ? null : current));
    });
    if (ok) message.success(label('MCP 接入设置已保存', 'MCP settings saved'));
    return ok;
  };

  const updateSettings = (patch) => setSettingsDraft((current) => ({ ...(current || data.settings), ...patch }));
  const copy = async (value) => {
    try {
      await navigator.clipboard.writeText(value);
      message.success(label('已复制', 'Copied'));
    } catch {
      message.error(label('复制失败，请手动选择文本复制。', 'Copy failed. Select the text and copy manually.'));
    }
  };

  const updateProfile = (key, value) => setEditing((current) => ({ ...current, [key]: value }));
  const managementSupported =
    editing?.market_type === 'swap' &&
    editing?.exit_mode === 'independent_exits' &&
    ['binance', 'okx'].includes(
      exchangeProfiles.find((profile) => profile.profile_id === editing?.exchange_profile_id)?.exchange?.toLowerCase(),
    );
  const profileValidation = editing
    ? managementError(editing, {
        supported: managementSupported,
        symbols: editing.symbol_scope === 'all' ? null : editing.symbols,
        zh,
      })
    : '';
  const activeKeys = (data?.keys || []).filter((key) => !key.revoked);
  const connectionKey = activeKeys.find((key) => key.id === selectedKey);
  const connectionConfig = JSON.stringify(
    {
      mcpServers: {
        'crypto-agent': {
          url: data?.connection?.url || '',
          ...(connectionKey ? { headers: { Authorization: `Bearer ${connectionKey.secret}` } } : {}),
        },
      },
    },
    null,
    2,
  );
  const suggestedOrigin = mcpSuggestedOrigin(window.location.origin);

  if (loading) return <Card className="panel-card loading-card"><Spin /></Card>;
  if (!data) {
    return (
      <Alert
        type="error"
        title={error || label('MCP 配置加载失败', 'MCP settings unavailable')}
        action={<Button onClick={load}>{label('重试', 'Retry')}</Button>}
      />
    );
  }

  const profileRows = data.profiles || [];
  const oauthRows = data.oauth_connections || [];
  const toolRows = data.tools || [];
  const auditRows = data.audit || [];

  return (
    <div className="settings-stack">
      {error ? <Alert type="error" title={error} closable onClose={() => setError('')} /> : null}

      {section === 'mcp' ? (
        <>
          <Card
            className="panel-card"
            title={
              <Space size={8} wrap>
                <ApiOutlined />
                <span>{label('外部助手接入 (MCP)', 'External Assistants (MCP)')}</span>
                <Tag color={data.settings?.enabled ? 'green' : 'default'} style={{ margin: 0 }}>
                  {data.settings?.enabled ? label('已启用', 'Enabled') : label('未启用', 'Disabled')}
                </Tag>
              </Space>
            }
            extra={
              <Button size="small" icon={<ReloadOutlined />} onClick={load}>
                {label('刷新', 'Refresh')}
              </Button>
            }
          >
            <div className="settings-form-grid">
              <div className="form-field">
                <label>{label('启用 MCP', 'Enable MCP')}</label>
                <Switch checked={settings.enabled} onChange={(enabled) => updateSettings({ enabled })} />
              </div>
              <div className="form-field">
                <label>{label('服务公开地址', 'Public service origin')}</label>
                <Input
                  value={settings.public_url}
                  placeholder="https://agent.example.com"
                  onChange={(event) => updateSettings({ public_url: event.target.value })}
                />
              </div>
            </div>
            <Space wrap style={{ marginTop: 14 }}>
              <Button type="primary" size="small" loading={busy} onClick={() => saveSettings()}>
                {label('保存接入设置', 'Save settings')}
              </Button>
              <Button
                size="small"
                disabled={
                  busy ||
                  !suggestedOrigin ||
                  (suggestedOrigin === settings.public_url && suggestedOrigin === data.settings.public_url)
                }
                onClick={() => saveSettings({ ...settings, public_url: suggestedOrigin })}
              >
                {label('使用当前域名并保存', 'Use current origin')}
              </Button>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {suggestedOrigin || label('请通过公网 HTTPS 域名访问后使用当前域名。', 'Open via public HTTPS origin.')}
              </Text>
            </Space>

            {data.connection?.restart_required ? (
              <Alert
                style={{ marginTop: 12 }}
                type="warning"
                showIcon
                title={label('公开地址已保存，需重启后端生效', 'Public origin saved; restart backend to apply')}
                description={
                  data.connection.active_public_url
                    ? `${label('当前运行地址', 'Active origin')}: ${data.connection.active_public_url}`
                    : undefined
                }
              />
            ) : null}

            <McpConnectionSetup
              key={`${data.settings.public_url}:${data.settings.enabled}:${data.connection?.active_public_url}:${data.connection?.restart_required}`}
              connection={data.connection}
              savedSettings={data.settings}
              draftSettings={settings}
              locale={locale}
              busy={busy}
            />

            <Collapse
              style={{ marginTop: 14 }}
              size="small"
              items={[
                {
                  key: 'other-clients',
                  label: label('其他 MCP 客户端：API Key / JSON 配置', 'Other MCP clients: API key / JSON config'),
                  children: (
                    <div className="settings-stack">
                      <Select
                        aria-label={label('连接使用的 API Key', 'Connection API key')}
                        allowClear
                        value={selectedKey || undefined}
                        onChange={(value) => setSelectedKey(value || '')}
                        options={activeKeys.map((key) => ({ value: key.id, label: key.name }))}
                        placeholder={label('选择 API Key 生成配置', 'Select an API key')}
                      />
                      <pre className="settings-code" style={{ margin: 0 }}>
                        {connectionConfig}
                      </pre>
                      <div>
                        <Button size="small" icon={<CopyOutlined />} onClick={() => copy(connectionConfig)}>
                          {label('复制连接配置', 'Copy JSON')}
                        </Button>
                      </div>
                    </div>
                  ),
                },
              ]}
            />
          </Card>

          <Card
            className="panel-card"
            title={
              <Space size={8}>
                <KeyOutlined />
                <span>API Keys</span>
                <Tag style={{ margin: 0 }}>{activeKeys.length}</Tag>
              </Space>
            }
            extra={
              <Button
                size="small"
                icon={<PlusOutlined />}
                onClick={() => setKeyDraft({ name: '', scopes: ['read'], profile_ids: [] })}
              >
                {label('创建 API Key', 'Create key')}
              </Button>
            }
          >
            {activeKeys.length ? (
              <div className="settings-stack">
                {activeKeys.map((key) => (
                  <div
                    key={key.id}
                    style={{
                      display: 'grid',
                      gap: 8,
                      paddingBottom: 12,
                      borderBottom: '1px solid var(--border-subtle)',
                    }}
                  >
                    <Space wrap size={6}>
                      <Text strong>{key.name}</Text>
                      <Tag color={key.key_type === 'paper' ? 'blue' : 'default'}>
                        {key.key_type === 'paper' ? 'Paper' : label('真实交易', 'Live')}
                      </Tag>
                      {key.scopes.map((scope) => (
                        <Tag key={scope}>{scope}</Tag>
                      ))}
                      <Popconfirm
                        title={label('撤销并删除此 API Key？', 'Revoke and delete this API key?')}
                        onConfirm={() => mutate(() => api.delete(`/mcp/keys/${key.id}`))}
                      >
                        <Button size="small" danger type="text">
                          {label('撤销', 'Revoke')}
                        </Button>
                      </Popconfirm>
                    </Space>
                    <Space.Compact style={{ width: '100%' }}>
                      <Input size="small" value={key.secret} readOnly />
                      <Button size="small" icon={<CopyOutlined />} onClick={() => copy(key.secret)} />
                    </Space.Compact>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {label('范围', 'Scope')}:{' '}
                      {key.key_type === 'paper'
                        ? label(`模拟账户 · ${key.paper_namespace}`, `Paper · ${key.paper_namespace}`)
                        : key.profile_ids.join(' · ') || label('仅共享消息', 'Shared news only')}
                    </Text>
                  </div>
                ))}
              </div>
            ) : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={label('尚未创建 API Key', 'No API keys yet')} />
            )}
          </Card>

          <Card
            className="panel-card"
            title={
              <Space size={8}>
                <span>{label('交易连接配置', 'Trading Connection Profiles')}</span>
                <Tag style={{ margin: 0 }}>{profileRows.length}</Tag>
              </Space>
            }
            extra={
              <Button
                size="small"
                icon={<PlusOutlined />}
                onClick={() => {
                  setEditing(blankProfile());
                  setNewProfile(true);
                }}
              >
                {label('新建配置', 'New profile')}
              </Button>
            }
          >
            <Table
              size="small"
              rowKey="profile_id"
              dataSource={profileRows}
              pagination={false}
              scroll={{ x: 640 }}
              locale={{
                emptyText: (
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description={label('先创建交易账户，再建立 MCP 连接配置。', 'Create an exchange account first.')}
                  />
                ),
              }}
              columns={[
                {
                  title: label('名称', 'Name'),
                  dataIndex: 'name',
                  render: (val, record) => (
                    <Space size={6} wrap>
                      <Text strong>{val || record.profile_id}</Text>
                      <Tag>{record.market_type === 'spot' ? label('现货', 'Spot') : label('合约', 'Perp')}</Tag>
                    </Space>
                  ),
                },
                {
                  title: label('账户', 'Account'),
                  dataIndex: 'exchange_profile_id',
                  render: (id) => exchangeProfiles.find((item) => item.profile_id === id)?.name || id,
                },
                {
                  title: label('标的范围', 'Symbols'),
                  render: (_, record) =>
                    record.symbol_scope === 'all'
                      ? label('全部标的', 'All symbols')
                      : (record.symbols || []).join(' · ') || '—',
                },
                {
                  title: label('状态', 'Status'),
                  dataIndex: 'enabled',
                  width: 90,
                  render: (enabled) => (
                    <Tag color={enabled ? 'green' : 'default'}>
                      {enabled ? label('启用', 'Enabled') : label('暂停', 'Paused')}
                    </Tag>
                  ),
                },
                {
                  title: label('操作', 'Actions'),
                  width: 130,
                  render: (_, record) => (
                    <Space size={4}>
                      <Button
                        size="small"
                        onClick={() => {
                          setEditing(mcpProfileDraft(record));
                          setNewProfile(false);
                        }}
                      >
                        {label('编辑', 'Edit')}
                      </Button>
                      <Popconfirm
                        title={label(
                          '删除此连接配置？已有交易记录的配置只能停用。',
                          'Delete this profile? Profiles with history must be disabled.',
                        )}
                        onConfirm={() => mutate(() => api.delete(`/mcp/profiles/${encodeURIComponent(record.profile_id)}`))}
                      >
                        <Button size="small" danger>
                          {label('删除', 'Delete')}
                        </Button>
                      </Popconfirm>
                    </Space>
                  ),
                },
              ]}
            />
          </Card>

          {/* Low-frequency diagnostics & catalogs collapsed by default */}
          <Collapse
            items={[
              {
                key: 'tools',
                label: (
                  <Space size={8}>
                    <span>{label('可用工具目录', 'Available Tools')}</span>
                    <Tag style={{ margin: 0 }}>{toolRows.length}</Tag>
                  </Space>
                ),
                children: (
                  <>
                    <McpToolCatalog tools={toolRows} zh={zh} />
                    <Paragraph type="secondary" style={{ marginTop: 12, marginBottom: 0, fontSize: 12 }}>
                      {label(
                        '交易请求必须携带稳定 operation_id；同一请求重试返回原回执。',
                        'Trade requests require a stable operation_id; retries return the original receipt.',
                      )}
                    </Paragraph>
                  </>
                ),
              },
              {
                key: 'oauth',
                label: (
                  <Space size={8}>
                    <span>{label('OAuth 授权连接', 'OAuth Connections')}</span>
                    <Tag style={{ margin: 0 }}>{oauthRows.length}</Tag>
                  </Space>
                ),
                children: oauthRows.length ? (
                  <div className="settings-stack">
                    {oauthRows.map((connection) => (
                      <div key={connection.id}>
                        <Space wrap>
                          <Text strong>{connection.name}</Text>
                          {connection.scopes.map((scope) => (
                            <Tag key={scope}>{scope}</Tag>
                          ))}
                          {connection.revoked ? (
                            <Tag>{label('已撤销', 'Revoked')}</Tag>
                          ) : (
                            <Popconfirm
                              title={label('撤销此客户端的全部访问权限？', 'Revoke all access for this connection?')}
                              onConfirm={() => mutate(() => api.delete(`/mcp/oauth-grants/${connection.id}`))}
                            >
                              <Button size="small" danger>
                                {label('撤销', 'Revoke')}
                              </Button>
                            </Popconfirm>
                          )}
                        </Space>
                        <Paragraph type="secondary" style={{ marginTop: 6, marginBottom: 0, fontSize: 12 }}>
                          {label('配置范围', 'Profiles')}: {connection.profile_ids.join(' · ') || label('仅共享消息', 'Shared news only')}{' '}
                          · {label('到期', 'Expires')}: {new Date(connection.expires_at * 1000).toLocaleString()}
                        </Paragraph>
                      </div>
                    ))}
                  </div>
                ) : (
                  <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={label('尚未建立 OAuth 连接', 'No OAuth connections yet')} />
                ),
              },
              {
                key: 'audit',
                label: (
                  <Space size={8}>
                    <span>{label('最近调用审计', 'Recent Calls')}</span>
                    <Tag style={{ margin: 0 }}>{auditRows.length}</Tag>
                  </Space>
                ),
                children: (
                  <Table
                    size="small"
                    rowKey="id"
                    dataSource={auditRows}
                    pagination={{ pageSize: 8 }}
                    scroll={{ x: 640 }}
                    columns={[
                      {
                        title: label('时间', 'Time'),
                        dataIndex: 'timestamp',
                        render: (value) => <span className="tabular-num">{new Date(value * 1000).toLocaleString()}</span>,
                      },
                      { title: label('工具', 'Tool'), dataIndex: 'tool' },
                      { title: label('配置', 'Profile'), dataIndex: 'profile_id' },
                      {
                        title: label('结果', 'Status'),
                        dataIndex: 'status',
                        render: (value) => (
                          <Tag color={value === 'failed' ? 'red' : value === 'unknown' ? 'orange' : 'default'}>{value}</Tag>
                        ),
                      },
                    ]}
                    expandable={{
                      expandedRowRender: (record) => (
                        <pre className="settings-code" style={{ margin: 0 }}>
                          {JSON.stringify(
                            {
                              operation_id: record.operation_id,
                              principal: record.principal,
                              result: (() => {
                                try {
                                  return JSON.parse(record.result);
                                } catch {
                                  return record.result;
                                }
                              })(),
                            },
                            null,
                            2,
                          )}
                        </pre>
                      ),
                    }}
                  />
                ),
              },
            ]}
          />
        </>
      ) : null}

      {section === 'paper' ? (
        <Suspense fallback={<Card className="panel-card loading-card"><Spin /></Card>}>
          <PaperTradingPanel
            settings={data.paper_settings}
            mcpSettings={data.settings}
            connection={data.connection}
            keys={activeKeys.filter((key) => key.key_type === 'paper')}
            tools={data.tools || []}
            busy={busy}
            zh={zh}
            onSettingsSaved={acceptPaperSettings}
            onCreateKey={() =>
              setKeyDraft({
                name: 'QQBot Paper',
                key_type: 'paper',
                paper_namespace: 'qqbot',
                scopes: ['read', 'trade'],
                profile_ids: [],
              })
            }
            onRevokeKey={(keyId) => mutate(() => api.delete(`/mcp/keys/${keyId}`))}
            onEnableMcp={() => saveSettings({ ...data.settings, enabled: true })}
            onNavigateMcp={onNavigateTab ? () => onNavigateTab('mcp') : undefined}
            onCopy={copy}
          />
        </Suspense>
      ) : null}

      <Modal
        open={Boolean(editing)}
        title={label(newProfile ? '新建连接配置' : '编辑连接配置', newProfile ? 'New connection profile' : 'Edit connection profile')}
        onCancel={() => setEditing(null)}
        confirmLoading={busy}
        okButtonProps={{
          disabled:
            !editing?.exchange_profile_id ||
            (editing?.symbol_scope !== 'all' && !editing?.symbols?.length) ||
            Boolean(profileValidation),
        }}
        onOk={async () => {
          if (await mutate(() => api.put(`/mcp/profiles/${encodeURIComponent(editing.profile_id)}`, mcpProfilePayload(editing)))) {
            setEditing(null);
          }
        }}
        width={720}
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
              <Input value={editing.name} onChange={(event) => updateProfile('name', event.target.value)} />
            </div>
            <div className="form-field">
              <label>ID</label>
              <Input disabled={!newProfile} value={editing.profile_id} onChange={(event) => updateProfile('profile_id', event.target.value)} />
            </div>
            <div className="form-field">
              <label>{label('市场', 'Market')}</label>
              <Select
                value={editing.market_type}
                options={[
                  { value: 'swap', label: label('合约', 'Perpetual') },
                  { value: 'spot', label: label('现货', 'Spot') },
                ]}
                onChange={(value) => setEditing({ ...editing, market_type: value, exchange_profile_id: '', symbols: [] })}
              />
            </div>
            <div className="form-field">
              <label>{label('已保存的交易账户', 'Saved exchange account')}</label>
              <Select
                value={editing.exchange_profile_id || undefined}
                options={exchangeProfiles
                  .filter((profile) => (profile.market_type || 'swap') === editing.market_type)
                  .map((profile) => ({ value: profile.profile_id, label: profile.name || profile.profile_id }))}
                onChange={(value) => setEditing({ ...editing, exchange_profile_id: value, symbols: [] })}
              />
            </div>
            <div className="form-field">
              <label>{label('标的范围', 'Symbol scope')}</label>
              <Select
                aria-label={label('MCP 标的范围', 'MCP symbol scope')}
                value={editing.symbol_scope}
                options={[
                  { value: 'selected', label: label('仅所选标的', 'Selected symbols only') },
                  { value: 'all', label: label('不限制标的', 'All tradable symbols') },
                ]}
                onChange={(value) => updateProfile('symbol_scope', value)}
              />
            </div>
            <div className="form-field">
              <label>{label('启用', 'Enabled')}</label>
              <Switch checked={editing.enabled} onChange={(value) => updateProfile('enabled', value)} />
            </div>
            <div className="form-field settings-full-width">
              <label>{label('允许交易的标的', 'Allowed symbols')}</label>
              {editing.symbol_scope === 'all' ? (
                <Alert
                  type="info"
                  showIcon
                  title={label('不限制标的', 'All tradable symbols')}
                  description={
                    editing.market_type === 'spot'
                      ? label(
                          '允许此交易账户的所有有效现货标的，仍受连接权限与每次调用额度约束。',
                          'Allows all valid spot symbols on this account, subject to connection permissions and per-call allowance.',
                        )
                      : label(
                          '允许此交易账户的所有有效线性永续合约，仍受连接权限与杠杆上限约束。',
                          'Allows all valid linear perpetuals on this account, subject to connection permissions and leverage cap.',
                        )
                  }
                />
              ) : (
                <McpSymbolPicker
                  key={`${editing.profile_id}:${editing.exchange_profile_id}:${editing.market_type}`}
                  profileId={editing.exchange_profile_id}
                  marketType={editing.market_type}
                  value={editing.symbols}
                  onChange={(value) => updateProfile('symbols', value)}
                  locale={locale}
                />
              )}
            </div>
            {editing.market_type === 'swap' ? (
              <>
                <div className="form-field">
                  <label>{label('MCP 杠杆上限', 'MCP leverage cap')}</label>
                  <InputNumber min={1} max={125} value={editing.max_leverage} onChange={(value) => updateProfile('max_leverage', value ?? 5)} />
                </div>
                <div className="form-field">
                  <label>{label('配置杠杆', 'Configured leverage')}</label>
                  <InputNumber min={1} max={editing.max_leverage} value={editing.leverage} onChange={(value) => updateProfile('leverage', value ?? 1)} />
                </div>
                <div className="form-field">
                  <label>{label('退出模式', 'Exit mode')}</label>
                  <Select
                    value={editing.exit_mode}
                    options={[
                      { value: 'attached_required', label: label('必须附带 TP / SL', 'Required TP / SL') },
                      { value: 'attached_optional', label: label('可选 TP / SL', 'Optional TP / SL') },
                      { value: 'independent_exits', label: label('独立退出委托', 'Independent exit orders') },
                    ]}
                    onChange={(value) => updateProfile('exit_mode', value)}
                  />
                </div>
              </>
            ) : (
              <div className="form-field">
                <label>{label('每次调用计价币额度', "Amount in call's quote currency")}</label>
                <InputNumber min={0.01} value={editing.spot_allowance} onChange={(value) => updateProfile('spot_allowance', value ?? 100)} />
              </div>
            )}
            <div className="settings-full-width">
              <PositionManagementFields
                value={editing}
                savedPolicy={data.profiles?.find((profile) => profile.profile_id === editing.profile_id)?.position_management_policy}
                onChange={(patch) => setEditing((current) => ({ ...current, ...patch }))}
                locale={locale}
              />
            </div>
          </div>
        ) : null}
      </Modal>

      <Modal
        open={Boolean(keyDraft)}
        title={label('创建 API Key', 'Create API key')}
        onCancel={() => setKeyDraft(null)}
        confirmLoading={busy}
        onOk={async () => {
          if (await mutate(() => api.post('/mcp/keys', keyDraft))) setKeyDraft(null);
        }}
      >
        {keyDraft ? (
          <div className="settings-stack">
            <Input
              placeholder={label('名称，例如 Workbuddy', 'Name, for example Workbuddy')}
              value={keyDraft.name}
              onChange={(event) => setKeyDraft({ ...keyDraft, name: event.target.value })}
            />
            <Select
              aria-label={label('Key 类型', 'Key type')}
              value={keyDraft.key_type || 'live'}
              options={[
                { value: 'live', label: label('真实交易 / 共享情报', 'Live trading / shared intelligence') },
                { value: 'paper', label: label('Paper 模拟交易 · QQBot', 'Paper trading · QQBot') },
              ]}
              onChange={(key_type) =>
                setKeyDraft({
                  ...keyDraft,
                  key_type,
                  profile_ids: [],
                  paper_namespace: keyDraft.paper_namespace || 'qqbot',
                  scopes: ['read', ...(key_type === 'paper' ? ['trade'] : [])],
                })
              }
            />
            <Checkbox.Group
              value={keyDraft.scopes}
              options={[
                { value: 'read', label: label('查询', 'Read'), disabled: true },
                { value: 'trade', label: label('交易', 'Trade') },
                ...(keyDraft.key_type === 'paper' ? [] : [{ value: 'cancel', label: label('撤单', 'Cancel') }]),
              ]}
              onChange={(scopes) => setKeyDraft({ ...keyDraft, scopes: [...new Set(['read', ...scopes])] })}
            />
            {keyDraft.key_type === 'paper' ? (
              <>
                <Input
                  aria-label={label('Paper 命名空间', 'Paper namespace')}
                  value={keyDraft.paper_namespace}
                  onChange={(event) => setKeyDraft({ ...keyDraft, paper_namespace: event.target.value })}
                />
                <Text type="secondary">
                  {label(
                    '同一命名空间的 Paper Keys 可访问相同用户账户。QQBot 应从可信消息事件取得用户 ID。',
                    'Paper keys in the same namespace share user accounts. QQBot must supply user IDs from trusted message events.',
                  )}
                </Text>
              </>
            ) : (
              <Select
                mode="multiple"
                placeholder={label('允许访问的配置', 'Allowed profiles')}
                value={keyDraft.profile_ids}
                options={(data.profiles || []).map((profile) => ({ value: profile.profile_id, label: profile.name }))}
                onChange={(profile_ids) => setKeyDraft({ ...keyDraft, profile_ids })}
              />
            )}
          </div>
        ) : null}
      </Modal>
    </div>
  );
}
