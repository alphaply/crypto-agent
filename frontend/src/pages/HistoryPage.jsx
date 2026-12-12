import React, { useEffect, useMemo, useState } from 'react';
import { Alert, Card, Empty, Grid, Pagination, Select, Skeleton, Tag } from 'antd';
import EquityCompareChart from '../components/EquityCompareChart';
import MarkdownBlock from '../components/MarkdownBlock';
import { api } from '../lib/api';
import { usePreferences } from '../app/usePreferences';
import './DashboardPage.css';

const { useBreakpoint } = Grid;

function HistoryReview({ record, defaultOpen = false, locale }) {
  const preview = String(record.content || '').replace(/[#*>`]/g, '').replace(/\s+/g, ' ').trim();
  return (
    <details className="history-review-item" open={defaultOpen}>
      <summary className="history-review-summary">
        <span className="history-review-meta">
          <strong className="tabular-num">{record.timestamp || '-'}</strong>
          <span className="history-review-tags">
            <Tag>{record.config_id || 'ALL'}</Tag>
            {record.agent_name ? <Tag color="blue">{record.agent_name}</Tag> : null}
            {record.timeframe ? <Tag>{record.timeframe}</Tag> : null}
          </span>
        </span>
        <span className="history-review-preview">
          {preview.slice(0, 180)}
          {preview.length > 180 ? '…' : ''}
        </span>
        <span className="history-review-toggle">
          <span className="when-collapsed">{locale === 'zh' ? '查看复盘' : 'Read review'}</span>
          <span className="when-expanded">{locale === 'zh' ? '收起复盘' : 'Collapse review'}</span>
        </span>
      </summary>
      <div className="history-review-content">
        <MarkdownBlock content={record.content || ''} />
      </div>
    </details>
  );
}

export default function HistoryPage() {
  const { t, locale, selectedSymbol, setSelectedSymbol } = usePreferences();
  const zh = locale === 'zh';
  const screens = useBreakpoint();
  const isMobile = !screens.md;
  const [payload, setPayload] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [configId, setConfigId] = useState('ALL');
  const [compareIds, setCompareIds] = useState([]);
  const [pagination, setPagination] = useState({ symbol: selectedSymbol, page: 1 });
  const page = pagination.symbol === selectedSymbol ? pagination.page : 1;
  const setPage = (value) => setPagination({ symbol: selectedSymbol, page: value });
  const changeCompareIds = (value) => {
    setPage(1);
    setCompareIds(value);
  };

  useEffect(() => {
    let mounted = true;
    async function load() {
      setLoading(true);
      setError('');
      try {
        const requestedSymbol = selectedSymbol;
        const bootstrap = await api.get('/public/dashboard', { params: requestedSymbol ? { symbol: requestedSymbol } : {} });
        const nextSymbol = requestedSymbol || bootstrap.data.current_symbol;
        const response = await api.get('/public/history', {
          params: {
            symbol: nextSymbol,
            config_id: configId,
            page,
            compare_ids: compareIds.join(','),
          },
        });
        if (!mounted) return;
        if (nextSymbol && nextSymbol !== selectedSymbol) {
          setSelectedSymbol(nextSymbol);
        }
        setPayload({
          symbols: bootstrap.data.symbols,
          history: response.data,
        });
        setCompareIds((prev) => {
          const allowed = new Set(response.data.active_agents || []);
          const filtered = prev.filter((item) => allowed.has(item));
          return filtered.length === prev.length ? prev : filtered;
        });
      } catch (err) {
        if (mounted) setError(err.message || 'Failed to load history');
      } finally {
        if (mounted) setLoading(false);
      }
    }
    load();
    return () => {
      mounted = false;
    };
  }, [selectedSymbol, configId, compareIds, page, setSelectedSymbol]);

  const compareSeries = useMemo(() => payload?.history?.history_compare_series || [], [payload]);
  const summaries = useMemo(() => payload?.history?.summaries || [], [payload]);

  const groupedSummaries = useMemo(() => {
    if (compareIds.length < 2 || isMobile) return null;
    const groups = {};
    compareIds.forEach((id) => {
      groups[id] = [];
    });
    summaries.forEach((record) => {
      const key = record.config_id;
      if (groups[key]) groups[key].push(record);
    });
    return groups;
  }, [compareIds, summaries, isMobile]);

  const totalPnl = Number(payload?.history?.pnl_stats?.total_pnl || 0);
  const pnlClass = totalPnl > 0 ? 'ds-value-positive' : totalPnl < 0 ? 'ds-value-negative' : '';

  return (
    <div className="boxed-page history-page">
      <div className="page-header" style={{ marginBottom: 0 }}>
        <div className="page-header__main">
          <h1 className="page-header__title">{t('history')}</h1>
        </div>
        <div className="history-header-controls">
          <Select
            size="small"
            aria-label={zh ? '复盘任务' : 'Review task'}
            value={configId}
            options={[
              { label: zh ? '全部任务' : 'All tasks', value: 'ALL' },
              ...((payload?.history?.active_agents || []).map((item) => ({ label: item, value: item })) || []),
            ]}
            onChange={(value) => {
              setPage(1);
              setConfigId(value);
            }}
          />
          <Select
            size="small"
            mode="multiple"
            aria-label={zh ? '对比任务' : 'Compare tasks'}
            maxTagCount="responsive"
            allowClear
            value={compareIds}
            options={
              (payload?.history?.compare_candidates || []).map((item) => ({
                label: `${item.label || item.config_id} · ${item.mode || '-'}`,
                value: item.config_id,
              })) || []
            }
            onChange={changeCompareIds}
            placeholder={zh ? '选择对比任务' : 'Compare tasks'}
          />
        </div>
      </div>

      {error ? <Alert type="error" title={error} showIcon /> : null}

      {loading ? (
        <Card className="panel-card">
          <Skeleton active paragraph={{ rows: 5 }} />
        </Card>
      ) : null}

      {!loading && payload?.history ? (
        <>
          <section className="kpi-grid">
            <div className="kpi-tile">
              <span className="kpi-tile__label">{t('totalTrades')}</span>
              <span className="kpi-tile__value">{payload.history.pnl_stats?.total_trades || 0}</span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">{t('totalPnl')}</span>
              <span className={`kpi-tile__value ${pnlClass}`}>
                {totalPnl >= 0 ? `+${totalPnl.toFixed(2)}` : totalPnl.toFixed(2)}
              </span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">{t('winRate')}</span>
              <span className="kpi-tile__value">
                {Number(payload.history.pnl_stats?.win_rate || 0).toFixed(2)}%
              </span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-tile__label">{t('symbolMode')}</span>
              <span className="kpi-tile__value">{payload.history.agent_mode || '—'}</span>
            </div>
          </section>

          {/* First-screen priority: Historical Review List comes BEFORE Equity Compare Chart */}
          <Card className="panel-card" title={t('historyReview')}>
            {summaries.length ? (
              groupedSummaries ? (
                <div
                  className="history-compare-grid"
                  style={{ gridTemplateColumns: `repeat(${Math.min(compareIds.length, 3)}, 1fr)` }}
                >
                  {compareIds.map((cid) => (
                    <div key={cid} className="history-compare-col">
                      <div className="history-compare-col-header">
                        <Tag color="blue">{cid}</Tag>
                      </div>
                      {(groupedSummaries[cid] || []).length ? (
                        (groupedSummaries[cid] || []).map((record, index) => (
                          <HistoryReview key={record.id} record={record} defaultOpen={index === 0} locale={locale} />
                        ))
                      ) : (
                        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('noData')} />
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="history-review-list">
                  {summaries.map((record, index) => (
                    <HistoryReview key={record.id} record={record} defaultOpen={index === 0} locale={locale} />
                  ))}
                </div>
              )
            ) : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('emptyHistory')} />
            )}
            <div className="history-pagination" style={{ marginTop: 12 }}>
              <Pagination
                size="small"
                current={payload.history.current_page}
                total={payload.history.total_count}
                pageSize={20}
                onChange={setPage}
                showSizeChanger={false}
                simple={isMobile}
                hideOnSinglePage={false}
              />
            </div>
          </Card>

          <details className="content-disclosure dashboard-prediction-disclosure">
            <summary>{t('equityCompare')}</summary>
            <EquityCompareChart series={compareSeries} selectedIds={compareIds} onSelectedIdsChange={changeCompareIds} />
          </details>
        </>
      ) : null}
    </div>
  );
}
