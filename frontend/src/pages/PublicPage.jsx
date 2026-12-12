import React, { useEffect, useState } from 'react';
import { Alert, Button, Card, Empty, Input, Segmented, Select, Skeleton, Space, Table, Tag, Typography } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import LineChart from '../components/LineChart';
import { api } from '../lib/api';
import { costEntries, dailyCostSeries } from '../lib/usage';
import { usePreferences } from '../app/usePreferences';
import './DashboardPage.css';

const { Paragraph, Text } = Typography;
const purposeNames = {
  decision: '交易决策',
  strategy_summary: '运行摘要',
  memory_review: '短期记忆',
  chat: '聊天',
  chat_summary: '聊天压缩',
  news_score: '消息评分',
  news_summary: '消息摘要',
  daily_summary: '历史每日归档',
  legacy: '历史统计',
};

export default function PublicPage() {
  const { t, locale } = usePreferences();
  const zh = locale === 'zh';
  const [payload, setPayload] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const [dimension, setDimension] = useState('providers');
  const [query, setQuery] = useState('');
  const [currency, setCurrency] = useState('USD');
  const unknown = zh ? '未知' : 'Unknown';

  useEffect(() => {
    const controller = new AbortController();
    api
      .get('/public/usage', { signal: controller.signal })
      .then((response) => {
        setPayload(response.data);
        setError('');
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(err.message || 'Failed to load usage');
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [revision]);

  const daily = payload?.daily || [];
  const summary = payload?.summary || {};
  const today = payload?.today || {};
  const currencies = [...new Set(daily.flatMap((row) => costEntries(row).map(([unit]) => unit)))].sort();
  const selectedCurrency = currencies.includes(currency) ? currency : currencies[0];
  const tokenSeries = [
    { name: t('dailyTokens'), data: [...daily].reverse().map((row) => ({ name: row.day, value: row.total })) },
  ];
  const costSeries = dailyCostSeries(daily, selectedCurrency);
  const field = { providers: 'provider_id', models: 'model', agents: 'config_id', purposes: 'purpose' }[dimension];
  const rows = (payload?.[dimension] || []).filter((row) =>
    `${row[field]} ${purposeNames[row[field]] || ''}`.toLowerCase().includes(query.toLowerCase()),
  );

  const formatCostSummary = (row) => {
    const entries = costEntries(row);
    if (!entries.length) return unknown;
    return entries
      .map(
        ([unit, value]) =>
          `${Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })} ${unit}`,
      )
      .join(' · ');
  };

  const renderCost = (row) => {
    const entries = costEntries(row);
    return (
      <Space direction="vertical" size={0}>
        {entries.length ? (
          entries.map(([unit, value]) => (
            <Text key={unit} className="tabular-num" strong>
              {Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 6 })}{' '}
              <Text type="secondary" style={{ fontWeight: 400 }}>
                {unit}
              </Text>
            </Text>
          ))
        ) : (
          <Text type="secondary">{unknown}</Text>
        )}
        {row.unpriced_calls > 0 ? (
          <Text type="secondary" style={{ fontSize: 12 }}>
            {row.unpriced_calls} {zh ? '次费用未知' : 'unpriced calls'}
          </Text>
        ) : null}
      </Space>
    );
  };

  const number = (value) => (value == null ? unknown : Number(value).toLocaleString());

  return (
    <div className="boxed-page usage-page">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div className="page-header__main">
          <h1 className="page-header__title">{zh ? '模型用量' : 'Model usage'}</h1>
          <span className="page-header__subtitle">
            {zh
              ? '按渠道、模型、任务与用途统计调用量与费用'
              : 'Token calls and known costs by provider, model, task, and purpose'}
          </span>
        </div>
        <div className="page-header__actions">
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={loading}
            onClick={() => {
              setLoading(true);
              setRevision((value) => value + 1);
            }}
          >
            {zh ? '刷新' : 'Refresh'}
          </Button>
        </div>
      </div>

      {error ? <Alert type="error" title={error} showIcon /> : null}

      {loading && !payload ? (
        <Card className="panel-card">
          <Skeleton active paragraph={{ rows: 5 }} />
        </Card>
      ) : null}

      {payload ? (
        <>
          <section className="kpi-grid">
            <div className="kpi-tile">
              <span className="kpi-tile__label">{zh ? '今日调用' : 'Calls today'}</span>
              <span className="kpi-tile__value">{number(today.calls || 0)}</span>
              <span className="kpi-tile__meta tabular-num">{number(today.total || 0)} tokens</span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">{zh ? '今日已知费用' : 'Known cost today'}</span>
              <span className="kpi-tile__value">{formatCostSummary(today)}</span>
              <span className="kpi-tile__meta tabular-num">
                {today.unpriced_calls > 0
                  ? `${today.unpriced_calls} ${zh ? '次未定价' : 'unpriced'}`
                  : zh
                    ? '按调用时费率计价'
                    : 'Saved call-time rates'}
              </span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">{t('totalTokens')}</span>
              <span className="kpi-tile__value">{number(summary.total_tokens_14d || 0)}</span>
              <span className="kpi-tile__meta tabular-num">
                {summary.tracked_models || payload.models?.length || 0} {zh ? '个模型' : 'models'}
              </span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">{zh ? '累计已知费用' : 'Total known cost'}</span>
              <span className="kpi-tile__value">{formatCostSummary(summary)}</span>
              <span className="kpi-tile__meta tabular-num">
                {summary.unpriced_calls > 0
                  ? `${summary.unpriced_calls} ${zh ? '次未定价' : 'unpriced'}`
                  : zh
                    ? '多币种分别汇总'
                    : 'Separated by currency'}
              </span>
            </div>
          </section>

          <div className="split-grid">
            <Card className="panel-card" title={t('dailyTokens')}>
              <div className="chart-wrap">
                {daily.length ? <LineChart series={tokenSeries} yName="Tokens" /> : <Empty description={t('noData')} />}
              </div>
            </Card>
            <Card
              className="panel-card"
              title={zh ? '每日已知费用' : 'Known daily cost'}
              extra={
                currencies.length ? (
                  <Select
                    size="small"
                    aria-label={zh ? '计价币种' : 'Cost currency'}
                    value={selectedCurrency}
                    onChange={setCurrency}
                    options={currencies.map((value) => ({ label: value, value }))}
                    style={{ width: 92 }}
                  />
                ) : null
              }
            >
              <div className="chart-wrap">
                {selectedCurrency ? (
                  <LineChart series={costSeries} yName={selectedCurrency} area />
                ) : (
                  <Empty description={zh ? '暂无已计价用量' : 'No priced usage yet'} />
                )}
              </div>
            </Card>
          </div>

          <Card className="panel-card" title={zh ? '用量明细' : 'Usage breakdown'}>
            <Space style={{ width: '100%', justifyContent: 'space-between', marginBottom: 14 }} wrap>
              <Segmented
                size="small"
                value={dimension}
                onChange={setDimension}
                options={[
                  { value: 'providers', label: zh ? '渠道' : 'Providers' },
                  { value: 'models', label: zh ? '模型' : 'Models' },
                  { value: 'agents', label: zh ? '任务' : 'Tasks' },
                  { value: 'purposes', label: zh ? '用途' : 'Purposes' },
                ]}
              />
              <Input.Search
                size="small"
                aria-label={zh ? '筛选用量' : 'Filter usage'}
                placeholder={zh ? '搜索名称' : 'Search name'}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                allowClear
                style={{ width: 220 }}
              />
            </Space>
            <Table
              size="small"
              rowKey={field}
              dataSource={rows}
              pagination={{ pageSize: 12, hideOnSinglePage: true }}
              scroll={{ x: 900 }}
              locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('noData')} /> }}
              columns={[
                {
                  title: zh ? '名称' : 'Name',
                  dataIndex: field,
                  render: (value) => (
                    <Space size={6}>
                      <Text strong>
                        {zh ? purposeNames[value] || (value === 'unknown' ? '未归属渠道' : value) : value}
                      </Text>
                      {value === 'legacy' ? <Tag>{zh ? '迁移' : 'Migrated'}</Tag> : null}
                    </Space>
                  ),
                },
                {
                  title: zh ? '调用' : 'Calls',
                  dataIndex: 'calls',
                  render: (value) => <span className="tabular-num">{number(value)}</span>,
                  sorter: (a, b) => a.calls - b.calls,
                },
                {
                  title: t('promptColumn'),
                  dataIndex: 'prompt',
                  render: (value) => <span className="tabular-num">{number(value)}</span>,
                },
                {
                  title: t('completionColumn'),
                  dataIndex: 'completion',
                  render: (value) => <span className="tabular-num">{number(value)}</span>,
                },
                {
                  title: zh ? '缓存读 / 写' : 'Cache read / write',
                  render: (_, row) => (
                    <span className="tabular-num">{`${number(row.cache_read_tokens)} / ${number(row.cache_write_tokens)}`}</span>
                  ),
                },
                {
                  title: zh ? '失败' : 'Failed',
                  dataIndex: 'failed_calls',
                  render: (value) => <span className="tabular-num">{number(value)}</span>,
                },
                {
                  title: zh ? '已知费用' : 'Known cost',
                  render: (_, row) => renderCost(row),
                },
              ]}
            />
            <Paragraph type="secondary" style={{ margin: '14px 0 0', fontSize: 12 }}>
              {zh
                ? '费用优先采用服务商返回值，否则按调用时的渠道费率估算；未知费用单独计数，不同币种分别展示。'
                : 'Provider-reported costs take precedence; otherwise costs use call-time channel rates. Unknown costs and currencies stay separate.'}
            </Paragraph>
          </Card>
        </>
      ) : null}
    </div>
  );
}
