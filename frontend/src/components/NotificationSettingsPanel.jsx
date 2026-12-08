import React, { useState } from 'react';
import { Alert, Button, Card, Input, Select, Space, Switch, Tag, Typography, message } from 'antd';
import { BellOutlined, SendOutlined } from '@ant-design/icons';
import { api } from '../lib/api';
import { usePreferences } from '../app/usePreferences';

const { Text } = Typography;

function NotifySecretField({ label, meta, onChange, onClear, placeholder, id }) {
  const { t } = usePreferences();
  return (
    <div className="form-field">
      <Space style={{ width: '100%', justifyContent: 'space-between' }}>
        <label htmlFor={id}>{label}</label>
        <Tag color={meta?.configured ? 'green' : 'default'}>
          {meta?.configured ? t('configured') : t('notConfigured')}
        </Tag>
      </Space>
      <Space.Compact style={{ width: '100%' }}>
        <Input
          id={id}
          value={meta?.value || ''}
          onChange={(event) => onChange(event.target.value)}
          placeholder={placeholder || t('notConfigured')}
          autoComplete="off"
          spellCheck={false}
        />
        <Button disabled={!meta?.value} onClick={() => navigator.clipboard.writeText(meta.value)}>
          {t('copy')}
        </Button>
        <Button onClick={onClear}>{t('clear')}</Button>
      </Space.Compact>
    </div>
  );
}

export default function NotificationSettingsPanel({
  value = {},
  secrets = {},
  onChange,
  onSecretChange,
}) {
  const { locale } = usePreferences();
  const zh = locale === 'zh';
  const [testing, setTesting] = useState('');
  const [testFeedback, setTestFeedback] = useState(null);

  const settings = {
    enabled: false,
    serverchan_enabled: false,
    pushplus_enabled: false,
    pushplus_topic: '',
    pushplus_template: 'html',
    webhook_enabled: false,
    webhook_headers: {},
    notify_real: true,
    notify_spot: true,
    notify_mock: false,
    notify_llm_error: true,
    ...value,
  };

  const update = (patch) => onChange?.({ ...settings, ...patch });

  const handleTest = async (channel) => {
    setTesting(channel);
    setTestFeedback(null);
    try {
      const response = await api.post('/config/notifications/test', {
        channel,
        notifications: settings,
        secrets: {
          notify_serverchan_sendkey: secrets.notify_serverchan_sendkey || {},
          notify_pushplus_token: secrets.notify_pushplus_token || {},
          notify_webhook_url: secrets.notify_webhook_url || {},
          notify_webhook_secret: secrets.notify_webhook_secret || {},
        },
      });
      const result = response.data?.results?.[channel];
      if (result?.ok) {
        message.success(zh ? '测试通知已发送，请查收手机/客户端消息' : 'Test notification sent');
        setTestFeedback({ type: 'success', text: `${channel}: ${result.message}` });
      } else {
        const errMsg = result?.message || (zh ? '发送失败' : 'Send failed');
        message.error(errMsg);
        setTestFeedback({ type: 'error', text: `${channel}: ${errMsg}` });
      }
    } catch (err) {
      const errMsg = err?.message || (zh ? '测试请求失败' : 'Test request failed');
      message.error(errMsg);
      setTestFeedback({ type: 'error', text: errMsg });
    } finally {
      setTesting('');
    }
  };

  return (
    <div className="runtime-tab-sections">
      <Alert
        type="info"
        showIcon
        message={zh ? '订单成交与异常通知推送' : 'Order Fill & Alert Notifications'}
        description={
          zh
            ? '当实盘合约、现货或模拟盘有新成交时自动推送通知卡片（15 分钟内的成交才会触发，历史补录不会刷屏；同一笔成交不会重复发送）。同时支持 LLM 模型调用报错提醒（同一模型每天最多推送一次，方便及时排查余额或密钥问题）。'
            : 'Automatically pushes formatted fill cards on new fills (only fills within 15 minutes are sent; duplicates and historical backfills are skipped), plus daily per-model LLM error alerts.'
        }
      />

      {testFeedback && (
        <Alert
          type={testFeedback.type}
          showIcon
          closable
          onClose={() => setTestFeedback(null)}
          title={testFeedback.text}
        />
      )}

      <div className="runtime-section-block">
        <Text strong className="runtime-section-title">
          {zh ? '总开关与默认推送范围' : 'Master Switch & Default Scope'}
        </Text>
        <div className="field-grid">
          <div className="form-field">
            <label>{zh ? '启用订单成交通知' : 'Enable fill notifications'}</label>
            <Switch checked={Boolean(settings.enabled)} onChange={(enabled) => update({ enabled })} />
          </div>
          <div className="form-field">
            <label>{zh ? '实盘合约默认推送' : 'Real futures default'}</label>
            <Switch checked={settings.notify_real !== false} onChange={(notify_real) => update({ notify_real })} />
          </div>
          <div className="form-field">
            <label>{zh ? '现货模式默认推送' : 'Spot mode default'}</label>
            <Switch checked={settings.notify_spot !== false} onChange={(notify_spot) => update({ notify_spot })} />
          </div>
          <div className="form-field">
            <label>{zh ? '模拟盘默认推送' : 'Mock strategy default'}</label>
            <Switch checked={Boolean(settings.notify_mock)} onChange={(notify_mock) => update({ notify_mock })} />
          </div>
          <div className="form-field">
            <label>{zh ? 'LLM 报错提醒（每模型每天 1 次）' : 'LLM error alerts (max 1/day per model)'}</label>
            <Switch checked={settings.notify_llm_error !== false} onChange={(notify_llm_error) => update({ notify_llm_error })} />
          </div>
        </div>
        <Text type="secondary" style={{ display: 'block', marginTop: 8 }}>
          {zh
            ? '单个任务可在「交易任务编辑抽屉」中单独覆盖这里的默认推送设置。'
            : 'Individual tasks can override these mode defaults in the task editor drawer.'}
        </Text>
      </div>

      <Card
        size="small"
        title={
          <Space>
            <BellOutlined />
            <span>{zh ? 'Server酱 (ServerChan)' : 'ServerChan'}</span>
          </Space>
        }
        extra={
          <Space>
            <Switch
              checked={Boolean(settings.serverchan_enabled)}
              onChange={(serverchan_enabled) => update({ serverchan_enabled })}
            />
            <Button
              size="small"
              icon={<SendOutlined />}
              loading={testing === 'serverchan'}
              onClick={() => handleTest('serverchan')}
            >
              {zh ? '发送测试通知' : 'Send test'}
            </Button>
          </Space>
        }
      >
        <div className="field-grid">
          <div className="field-span-2">
            <NotifySecretField
              id="notify-serverchan-sendkey"
              label="Server酱 SendKey"
              meta={secrets.notify_serverchan_sendkey}
              placeholder="SCT... 或 Server酱³ sctp..."
              onChange={(value) => onSecretChange?.('notify_serverchan_sendkey', { value, clear: false })}
              onClear={() => onSecretChange?.('notify_serverchan_sendkey', { value: '', clear: true })}
            />
            <Text type="secondary">
              {zh
                ? '自动识别 Turbo（SCT 开头）与 Server酱³（sctp 开头），发送 Markdown 表格卡片。'
                : 'Supports both Turbo (SCT...) and ServerChan3 (sctp...) keys with Markdown table formatting.'}
            </Text>
          </div>
        </div>
      </Card>

      <Card
        size="small"
        title={
          <Space>
            <BellOutlined />
            <span>PushPlus</span>
          </Space>
        }
        extra={
          <Space>
            <Switch
              checked={Boolean(settings.pushplus_enabled)}
              onChange={(pushplus_enabled) => update({ pushplus_enabled })}
            />
            <Button
              size="small"
              icon={<SendOutlined />}
              loading={testing === 'pushplus'}
              onClick={() => handleTest('pushplus')}
            >
              {zh ? '发送测试通知' : 'Send test'}
            </Button>
          </Space>
        }
      >
        <div className="field-grid">
          <div className="field-span-2">
            <NotifySecretField
              id="notify-pushplus-token"
              label="PushPlus Token"
              meta={secrets.notify_pushplus_token}
              placeholder={zh ? '填入 PushPlus Token' : 'Enter PushPlus token'}
              onChange={(value) => onSecretChange?.('notify_pushplus_token', { value, clear: false })}
              onClear={() => onSecretChange?.('notify_pushplus_token', { value: '', clear: true })}
            />
          </div>
          <div className="form-field">
            <label>{zh ? '消息模板' : 'Message template'}</label>
            <Select
              value={settings.pushplus_template || 'html'}
              onChange={(pushplus_template) => update({ pushplus_template })}
              options={[
                { value: 'html', label: zh ? '精致 HTML 卡片（推荐）' : 'Styled HTML Card (Recommended)' },
                { value: 'markdown', label: 'Markdown' },
              ]}
              style={{ width: '100%' }}
            />
          </div>
          <div className="form-field">
            <label>{zh ? '群组编码 Topic（可选）' : 'Group Topic (optional)'}</label>
            <Input
              value={settings.pushplus_topic || ''}
              onChange={(e) => update({ pushplus_topic: e.target.value })}
              placeholder={zh ? '留空发给个人' : 'Leave blank for personal delivery'}
            />
          </div>
        </div>
      </Card>

      <Card
        size="small"
        title={
          <Space>
            <BellOutlined />
            <span>{zh ? '自定义 Webhook' : 'Custom Webhook'}</span>
          </Space>
        }
        extra={
          <Space>
            <Switch
              checked={Boolean(settings.webhook_enabled)}
              onChange={(webhook_enabled) => update({ webhook_enabled })}
            />
            <Button
              size="small"
              icon={<SendOutlined />}
              loading={testing === 'webhook'}
              onClick={() => handleTest('webhook')}
            >
              {zh ? '发送测试通知' : 'Send test'}
            </Button>
          </Space>
        }
      >
        <div className="field-grid">
          <div className="field-span-2">
            <NotifySecretField
              id="notify-webhook-url"
              label="Webhook URL"
              meta={secrets.notify_webhook_url}
              placeholder="https://example.com/webhook"
              onChange={(value) => onSecretChange?.('notify_webhook_url', { value, clear: false })}
              onClear={() => onSecretChange?.('notify_webhook_url', { value: '', clear: true })}
            />
          </div>
          <div className="field-span-2">
            <NotifySecretField
              id="notify-webhook-secret"
              label={zh ? 'HMAC 签名密钥（可选）' : 'HMAC Signing Secret (optional)'}
              meta={secrets.notify_webhook_secret}
              placeholder={zh ? '填写后请求头附带 X-CryptoAgent-Signature' : 'Adds X-CryptoAgent-Signature header when set'}
              onChange={(value) => onSecretChange?.('notify_webhook_secret', { value, clear: false })}
              onClear={() => onSecretChange?.('notify_webhook_secret', { value: '', clear: true })}
            />
            <Text type="secondary">
              {zh
                ? 'POST JSON 结构包含 event、title、markdown 与 data（标的、均价、数量、盈亏、时间、理由）。'
                : 'Sends POST JSON with event, title, markdown, and structured data.'}
            </Text>
          </div>
        </div>
      </Card>

      <Card size="small" title={zh ? '通知效果预览（示例）' : 'Notification Preview (Sample)'}>
        <div
          style={{
            maxWidth: 520,
            background: 'var(--bg-subtle, #f8fafc)',
            border: '1px solid var(--border-soft, #e2e8f0)',
            borderRadius: 12,
            overflow: 'hidden',
          }}
        >
          <div style={{ height: 4, background: '#16a34a' }} />
          <div style={{ padding: '14px 16px' }}>
            <Space style={{ width: '100%', justifyContent: 'space-between' }} wrap>
              <strong>💰 [合约平空] BTC/USDT +28.56 USDT | 均价 94,100</strong>
              <Space size={4}>
                <Tag style={{ margin: 0 }}>{zh ? '实盘合约' : 'Real Futures'}</Tag>
                <Tag color="green" style={{ margin: 0 }}>{zh ? '平空' : 'Close Short'}</Tag>
              </Space>
            </Space>
            <div style={{ marginTop: 10, display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: '6px 12px', fontSize: 13 }}>
              <Text type="secondary">{zh ? '成交均价：' : 'Avg price: '}<strong>94,100 USDT</strong></Text>
              <Text type="secondary">{zh ? '成交数量：' : 'Quantity: '}<strong>0.02</strong></Text>
              <Text type="secondary">{zh ? '成交金额：' : 'Notional: '}<strong>1,882.00 USDT</strong></Text>
              <Text type="secondary">{zh ? '已实现盈亏：' : 'Realized PnL: '}<strong style={{ color: '#16a34a' }}>+28.56 USDT</strong></Text>
            </div>
            <div style={{ marginTop: 8, fontSize: 12, color: 'var(--text-muted)' }}>
              💡 {zh ? '策略理由：价格触及目标止盈位，执行平仓并推送成交卡片。' : 'Reason: Take-profit target reached.'}
            </div>
          </div>
        </div>
      </Card>
    </div>
  );
}
