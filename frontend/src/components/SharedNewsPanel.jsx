import React, { lazy, Suspense } from 'react';
import { Alert, Card, Empty, Skeleton, Space, Tag, Typography } from 'antd';
import { RadarChartOutlined, ClockCircleOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { usePreferences } from '../app/usePreferences';

const MarkdownBlock = lazy(() => import('./MarkdownBlock'));
const { Text } = Typography;

export default function SharedNewsPanel({ snapshot }) {
  const { locale } = usePreferences();
  const zh = locale === 'zh';
  const raw = snapshot?.raw || snapshot || {};
  const items = raw.items || [];
  const digest = raw.digest || raw.summary || '';
  const timestamp = raw.summary_as_of || snapshot?.timestamp || raw.as_of || raw.generated_at;
  const unavailable = Object.entries(raw.source_health || {}).filter(
    ([, state]) => !['ok', 'disabled'].includes(state.status),
  );
  const safeLink = (value) => /^https?:\/\//i.test(value || '');

  return (
    <Card
      className="panel-card shared-intelligence"
      title={
        <Space size={8}>
          <RadarChartOutlined />
          <span>{zh ? '共享市场情报' : 'Shared market intelligence'}</span>
          <Tag color="blue">1h</Tag>
        </Space>
      }
      extra={
        <Text type="secondary" className="tabular-num">
          {timestamp ? dayjs(timestamp).format('MM-DD HH:mm') : zh ? '等待首次更新' : 'Awaiting first update'}
        </Text>
      }
    >
      <div className="intelligence-status">
        <Text type="secondary">
          <ClockCircleOutlined /> {zh ? '所有任务共享同一份消息快照' : 'One snapshot shared by every task'}
        </Text>
        <Space wrap size={6}>
          <Tag>
            {zh ? '纳入' : 'Included'} {items.length}
          </Tag>
          {raw.filtered_count != null ? (
            <Tag>
              {zh ? '已评分' : 'Scored'} {raw.scored_count ?? '—'}
            </Tag>
          ) : null}
          {raw.next_update_at ? (
            <Text type="secondary" className="tabular-num">
              {zh ? '下次更新 ' : 'Next '}
              {dayjs(raw.next_update_at).format('HH:mm')}
            </Text>
          ) : null}
        </Space>
      </div>

      {raw.stale || raw.error ? (
        <Alert
          type="warning"
          showIcon
          title={zh ? '当前显示上次成功的情报快照' : 'Showing the last successful snapshot'}
          description={raw.error || undefined}
          style={{ marginBottom: 12 }}
        />
      ) : null}

      {unavailable.length > 0 ? (
        <Alert
          style={{ marginBottom: 12 }}
          type="warning"
          showIcon
          title={zh ? '部分消息来源缺失' : 'Some sources are unavailable'}
          description={unavailable.map(([id, state]) => `${id}: ${state.error || state.status}`).join(' · ')}
        />
      ) : null}

      <div className="intelligence-grid">
        <div className="intelligence-digest">
          {digest ? (
            <Suspense fallback={<Skeleton active paragraph={{ rows: 3 }} />}>
              <MarkdownBlock content={digest} />
            </Suspense>
          ) : (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={
                zh
                  ? '在系统设置中配置评分与摘要模型，完成后将每小时更新。'
                  : 'Configure scoring and summary models in Settings to begin hourly updates.'
              }
            />
          )}
        </div>
        <div className="intelligence-sources">
          {items.slice(0, 6).map((item, index) => (
            <article key={item.id || item.url || index}>
              <div className="intelligence-source-meta">
                <span>{item.source || item.category || 'News'}</span>
                {(item.scoring?.score ?? item.relevance_score) != null ? (
                  <Tag color="cyan" className="tabular-num">
                    {Number(item.scoring?.score ?? item.relevance_score).toFixed(1)}
                  </Tag>
                ) : null}
              </div>
              {safeLink(item.url) ? (
                <a href={item.url} target="_blank" rel="noreferrer">
                  {item.title}
                </a>
              ) : (
                <Text>{item.title}</Text>
              )}
            </article>
          ))}
          {items.length > 6 ? (
            <details className="content-disclosure">
              <summary>
                {zh ? '更多来源' : 'More sources'} ({items.length - 6})
              </summary>
              {items.slice(6).map((item, index) => (
                <article key={item.id || item.url || index}>
                  {safeLink(item.url) ? (
                    <a href={item.url} target="_blank" rel="noreferrer">
                      {item.title}
                    </a>
                  ) : (
                    item.title
                  )}
                </article>
              ))}
            </details>
          ) : null}
        </div>
      </div>
    </Card>
  );
}
