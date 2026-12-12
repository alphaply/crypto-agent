import { isAgentActive } from './agentRuntime.js';

// Polling execution tokens should not restart market-data requests or charts.
export function workspaceSignature(agents = []) {
  return JSON.stringify(agents.map((agent) => [agent.config_id, agent.timestamp, agent.market_timeframes, agent.symbols || [agent.symbol], agent.memory_update?.status]));
}

export function selectDashboardTab(agents = [], requested) {
  if (requested === 'compare') return 'compare';
  if (agents.some((agent) => agent.config_id === requested)) return requested;
  return (agents.find((agent) => agent.enabled !== false) || agents[0])?.config_id || 'compare';
}

export function selectAgentId(agents = [], requested) {
  return agents.some((agent) => agent.config_id === requested) ? requested
    : (agents.find((agent) => agent.enabled !== false) || agents[0])?.config_id || '';
}

export function filterAgents(agents = [], search = '', filter = 'all') {
  const query = search.trim().toLowerCase();
  return agents.filter((agent) => {
    if (filter === 'active' && !isAgentActive(agent)) return false;
    if (filter === 'enabled' && agent.enabled === false) return false;
    return !query || [agent.config_id, agent.title, agent.display_name, agent.model, agent.mode, ...(agent.symbols || [agent.symbol])].filter(Boolean).join(' ').toLowerCase().includes(query);
  });
}

export function activityRecordKey(row) {
  return JSON.stringify([row.config_id || '', row.symbol || '', row.activity_type || '',
    row.trade_id || row.id || row.order_id || '', row.event_type || '', row.timestamp || '']);
}

export function agentDisplayTitle(agent) {
  if (!agent) return '';
  const explicitTitle = String(agent.title || '').trim();
  if (explicitTitle) return explicitTitle;
  const rawDisplay = String(agent.display_name || '').trim();
  if (rawDisplay) {
    const cleaned = rawDisplay.replace(/\s*\((?:REAL|STRATEGY|SPOT_DCA)\)\s*$/i, '').trim();
    if (cleaned) return cleaned;
  }
  return String(agent.config_id || '').trim();
}

function finiteOrNull(value) {
  if (value === null || value === undefined || value === '') return null;
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}

export function extractSeriesLatestEquity(item) {
  if (!item) return null;
  const direct = finiteOrNull(item.latest_equity);
  if (direct !== null) return direct;
  const points = Array.isArray(item.points) ? item.points : [];
  for (let i = points.length - 1; i >= 0; i -= 1) {
    const val = finiteOrNull(points[i]?.equity);
    if (val !== null) return val;
  }
  return null;
}

export function extractSeriesReturnPct(item) {
  if (!item) return null;
  const direct = finiteOrNull(item.return_pct);
  if (direct !== null) return direct;
  const points = Array.isArray(item.points) ? item.points : [];
  for (let i = points.length - 1; i >= 0; i -= 1) {
    const val = finiteOrNull(points[i]?.holding_return_pct ?? points[i]?.return_pct);
    if (val !== null) return val;
  }
  return null;
}

export function findMatchedSeries(series = [], configId) {
  if (!configId || !Array.isArray(series)) return null;
  return (
    series.find(
      (item) =>
        item?.config_id === configId ||
        (Array.isArray(item?.config_ids) && item.config_ids.includes(configId)),
    ) || null
  );
}

export function resolveAgentLatestEquity(agent, matchedSeries = null) {
  if (agent && Object.prototype.hasOwnProperty.call(agent, 'latest_equity')) {
    return finiteOrNull(agent.latest_equity);
  }
  return extractSeriesLatestEquity(matchedSeries);
}

export function resolveAgentReturnPct(agent, matchedSeries = null) {
  if (agent && Object.prototype.hasOwnProperty.call(agent, 'return_pct')) {
    return finiteOrNull(agent.return_pct);
  }
  return extractSeriesReturnPct(matchedSeries);
}

export function normalizePositionSummary(agent) {
  const raw = agent?.position_summary;
  if (!raw || typeof raw !== 'object') {
    return {
      status: 'unknown',
      count: null,
      unrealized_pnl: null,
      observed_at: null,
      positions: [],
    };
  }
  const status =
    raw.status === 'open' || raw.status === 'flat' || raw.status === 'unknown'
      ? raw.status
      : 'unknown';
  const observedAt = finiteOrNull(raw.observed_at);

  if (status === 'flat') {
    return {
      status: 'flat',
      count: 0,
      unrealized_pnl: finiteOrNull(raw.unrealized_pnl) ?? 0,
      observed_at: observedAt,
      positions: [],
    };
  }

  if (status === 'open') {
    const positions = Array.isArray(raw.positions)
      ? raw.positions
          .filter((item) => item && typeof item === 'object')
          .map((item) => ({
            symbol: String(item.symbol || '').trim(),
            side: String(item.side || '').toUpperCase(),
            amount: finiteOrNull(item.amount),
            entry_price: finiteOrNull(item.entry_price),
            mark_price: finiteOrNull(item.mark_price),
            unrealized_pnl: finiteOrNull(item.unrealized_pnl),
          }))
      : [];
    const rawCount = finiteOrNull(raw.count);
    const count = rawCount !== null && rawCount >= 0 ? Math.trunc(rawCount) : positions.length;
    return {
      status: 'open',
      count,
      unrealized_pnl: finiteOrNull(raw.unrealized_pnl),
      observed_at: observedAt,
      positions,
    };
  }

  return {
    status: 'unknown',
    count: null,
    unrealized_pnl: null,
    observed_at: observedAt,
    positions: [],
  };
}

// Keep case intact: the API distinguishes one minute (1m) from one month (1M).
export const CHART_TIMEFRAME_STORAGE_KEY = 'crypto-agent-chart-timeframe';
export const CHART_TIMEFRAMES = ['1m', '5m', '15m', '30m', '1h', '4h', '1d', '1w', '1M'];
const DEFAULT_CHART_TIMEFRAMES = ['15m', '30m', '1h', '4h', '1d', '1w', '1M'];

export function isChartTimeframe(value) {
  return CHART_TIMEFRAMES.includes(value);
}

export function readChartTimeframe(storage) {
  try {
    const saved = (storage === undefined ? globalThis.localStorage : storage)?.getItem(CHART_TIMEFRAME_STORAGE_KEY);
    return isChartTimeframe(saved) ? saved : '1h';
  } catch {
    return '1h';
  }
}

export function saveChartTimeframe(value, storage) {
  if (!isChartTimeframe(value)) return false;
  try {
    const target = storage === undefined ? globalThis.localStorage : storage;
    if (!target) return false;
    target.setItem(CHART_TIMEFRAME_STORAGE_KEY, value);
    return true;
  } catch {
    // Private browsing or a full/disabled storage must not prevent chart use.
    return false;
  }
}

export function chartTimeframeOptions(configured, selected) {
  const valid = Array.isArray(configured) ? configured.filter(isChartTimeframe) : [];
  const options = new Set(valid.length ? valid : DEFAULT_CHART_TIMEFRAMES);
  if (isChartTimeframe(selected)) options.add(selected);
  return CHART_TIMEFRAMES.filter((value) => options.has(value));
}
