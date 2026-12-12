import React, { lazy, Suspense, useCallback, useMemo, useState } from 'react';
import { QuestionCircleOutlined, WarningOutlined } from '@ant-design/icons';
import { Empty, Segmented, Select, Spin, Tooltip } from 'antd';
import { usePreferences } from '../app/usePreferences';
import { equityPointValue } from '../lib/equitySeries';

const LineChart = lazy(() => import('./LineChart'));

function formatNumber(value) {
  if (value == null) return '—';
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return '—';
  return numeric.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

function formatPercent(value) {
  if (value == null) return '—';
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return '—';
  return `${numeric >= 0 ? '+' : ''}${numeric.toFixed(2)}%`;
}

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>'"]/g, (char) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    "'": '&#39;',
    '"': '&quot;',
  }[char]));
}

function EquityCompareChart({ series = [], selectedIds = [], onSelectedIdsChange }) {
  const { locale, t } = usePreferences();
  const zh = locale === 'zh';
  const [valueMode, setValueMode] = useState('equity');
  const allIds = useMemo(() => series.map((item) => item.config_id).filter(Boolean), [series]);
  const activeIds = selectedIds.length ? selectedIds : allIds;
  const visibleItems = useMemo(
    () => series.filter((item) => activeIds.includes(item.config_id)),
    [activeIds, series],
  );
  const plottedItems = useMemo(() => visibleItems.filter((item) => item.points?.length), [visibleItems]);
  const isReturnMode = valueMode === 'return';
  const hasSpot = visibleItems.some((item) => item.mode === 'SPOT_DCA');
  const unverifiedRealItems = useMemo(
    () => visibleItems.filter((item) => item.mode === 'REAL' && item.return_status !== 'ready'),
    [visibleItems],
  );

  const chartSeries = useMemo(
    () =>
      plottedItems.map((item) => ({
        name: item.label || item.config_id,
        data: (item.points || []).map((point) => ({
          name: point.date,
          value: equityPointValue(item, point, valueMode),
        })),
        calibrationDates: (item.points || []).filter((point) => point.calibrated).map((point) => point.date),
      })),
    [valueMode, plottedItems],
  );

  const tooltipFormatter = useCallback(
    (params = []) => {
      if (!params.length) return '';
      const date = escapeHtml(params[0]?.value?.[0] || '');
      const rows = params
        .map(
          (item) =>
            `<div>${item.marker}${escapeHtml(item.seriesName)} <strong>${isReturnMode ? formatPercent(item.value?.[1]) : formatNumber(item.value?.[1])}</strong></div>`,
        )
        .join('');
      return `<div class="equity-chart-tooltip"><strong>${date}</strong>${rows}</div>`;
    },
    [isReturnMode],
  );

  const valueFormatter = useCallback((value) => `${value}%`, []);

  const helpText = zh
    ? '实盘收益率 =（权益变化 − 转入 + 转出）/ 起点权益；划转不算盈亏，流水不完整时待核对。现货收益率按剩余持仓成本计算，虚线标记成本校准日。'
    : 'Live return = (equity change − deposits + withdrawals) / starting equity. Transfers are not profit; incomplete history awaits reconciliation. Spot return uses remaining holding cost; dashed lines mark calibrations.';

  return (
    <div className="equity-compare-content">
      <div className="equity-compare-toolbar">
        <div className="equity-compare-toolbar-left">
          <Segmented
            size="small"
            value={valueMode}
            options={[
              { label: zh ? '权益 / 市值' : 'Equity / Value', value: 'equity' },
              { label: zh ? '收益率' : 'Return', value: 'return' },
              ...(hasSpot ? [{ label: zh ? '投入记录' : 'Invested', value: 'invested' }] : []),
            ]}
            onChange={setValueMode}
          />
          <Tooltip title={helpText}>
            <QuestionCircleOutlined
              style={{ color: 'var(--text-muted)', cursor: 'help', fontSize: 14 }}
              aria-label={zh ? '计算口径说明' : 'Calculation note'}
            />
          </Tooltip>
        </div>

        <Select
          size="small"
          mode="multiple"
          allowClear
          maxTagCount="responsive"
          className="equity-compare-select"
          value={activeIds}
          options={series.map((item) => ({
            value: item.config_id,
            label: `${item.label || item.config_id} · ${item.mode || '-'}`,
          }))}
          onChange={(values) => onSelectedIdsChange?.(values)}
          placeholder={zh ? '筛选对比曲线' : 'Filter curves'}
        />
      </div>

      <div className="chart-wrap">
        {chartSeries.some((item) => item.data.some((point) => point.value != null)) ? (
          <Suspense fallback={<Spin />}>
            <LineChart
              series={chartSeries}
              yName={
                isReturnMode
                  ? '%'
                  : valueMode === 'invested'
                    ? zh
                      ? '投入记录'
                      : 'Invested'
                    : t('equity')
              }
              valueFormatter={isReturnMode ? valueFormatter : undefined}
              tooltipFormatter={tooltipFormatter}
            />
          </Suspense>
        ) : (
          <Empty description={t('noData')} />
        )}
      </div>

      {unverifiedRealItems.length > 0 ? (
        <div className="equity-compare-warning">
          <WarningOutlined />
          <span>
            {zh
              ? `实盘划转流水待核对：${unverifiedRealItems.map((i) => i.label || i.config_id).join('、')}`
              : `Live transfers awaiting reconciliation: ${unverifiedRealItems.map((i) => i.label || i.config_id).join(', ')}`}
          </span>
        </div>
      ) : null}
    </div>
  );
}

export default React.memo(EquityCompareChart);
