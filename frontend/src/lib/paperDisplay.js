export const PAPER_ACCOUNT_RULES = {
  zh: '北京时间每日零点按未还本金分段计单利。扣息看实际现金，挂单占用只影响可用余额。欠息已计入负现金，不计复利。仍有持仓或现货时可平仓、卖币、撤单、设置退出保护、合规减保证金或收款补足。空仓且净资产不大于零时破产，可收款、撤单、按可用余额还款。收款补清欠息且净资产转正后自动恢复。仅破产用户本人可通过 QQBot/MCP 明确发起下海重置。',
  en: 'Simple interest on outstanding principal is settled daily at midnight Beijing time. Settlement uses cash before order reservations. Unpaid interest is already included in negative cash and does not compound. Restricted accounts can close positions, sell spot, cancel orders, set exits, safely reduce margin or receive funds. With no positions or spot holdings, nonpositive net equity means bankruptcy. Bankrupt accounts can receive funds, cancel orders and repay from available cash. Incoming funds restore trading once interest is covered and net equity is positive. Only the bankrupt account owner may explicitly request a reset through QQBot/MCP.',
};

export const PAPER_VALUATION_UNAVAILABLE = {
  zh: '估值未知',
  en: 'Valuation unavailable',
};

export const PAPER_ACTION_LABELS = {
  open_long: ['开多', 'Open long'],
  open_short: ['开空', 'Open short'],
  buy: ['买入现货', 'Buy spot'],
  close_long: ['平多', 'Close long'],
  close_short: ['平空', 'Close short'],
  sell: ['卖出现货', 'Sell spot'],
  place_entry: ['下入场单', 'Place entry'],
  edit_entry: ['改入场单', 'Edit entry'],
  place_exit: ['下退出单', 'Place exit'],
  edit_exit: ['改退出单', 'Edit exit'],
  cancel_order: ['撤单', 'Cancel order'],
  set_protection: ['设置止盈止损', 'Set protection'],
  add_margin: ['追加保证金', 'Add margin'],
  reduce_margin: ['减少保证金', 'Reduce margin'],
  set_leverage: ['调整现仓杠杆', 'Set leverage'],
  borrow: ['借款', 'Borrow'],
  repay: ['还本金', 'Repay principal'],
  transfer_out: ['对外转出', 'Transfer out'],
  receive_transfer: ['接收转账', 'Receive transfer'],
  reset: ['下海重置', 'Reset account'],
};

const RESTRICTION_REASONS = {
  interest_due: ['未清欠息', 'Unpaid interest'],
  nonpositive_net_equity: ['空仓且净资产不大于零', 'No holdings with nonpositive net equity'],
};

const valuationReasons = {
  excluded_venue: ['存在 Binance 范围以外的历史资产或委托。', 'Historical assets or orders are outside the Binance scope.'],
  unresolved_origin: ['部分资产或委托的来源尚未核实。', 'The origin of some assets or orders has not been verified.'],
  missing_price_observation: ['缺少当前持仓的行情观察时间。', 'Missing price observation times for current holdings.'],
  paper_upgrade_pending: ['账本升级尚未完成，估值暂不可用。', 'Account ledger upgrade is pending; valuation is unavailable.'],
  paper_capital_unverified: ['用于计算收益的本金尚未核实。', 'The capital used to calculate returns has not been verified.'],
  paper_performance_scan_incomplete: ['历史交易记录尚未扫描完毕。', 'The historical trade scan is not complete yet.'],
  paper_historical_performance_unverified: ['部分历史交易收益尚不能确认为 Binance 范围内的收益。', 'Some historical trading returns cannot be verified within the Binance scope.'],
};

export function formatPaperAmount(value, zh) {
  if (value == null || value === '' || typeof value === 'boolean') return '—';
  const amount = Number(value);
  return Number.isFinite(amount)
    ? amount.toLocaleString(zh ? 'zh-CN' : 'en-US', { maximumFractionDigits: 8 })
    : '—';
}

export function paperFilterCount(filter) {
  if (!filter) return null;
  return ['excluded_resources', 'unresolved_resources'].reduce(
    (total, kind) => total + Object.values(filter[kind] || {}).reduce((sum, value) => sum + (Number(value) || 0), 0),
    0,
  );
}

export function paperValuationIncomplete(account) {
  return Boolean(account && (account.valuation_status === 'incomplete' || account.completeness?.valuation === 'incomplete'));
}

export function paperValuationReasons(account, zh) {
  const codes = account?.completeness?.reason_codes;
  return Array.isArray(codes) ? codes.map((code) => valuationReasons[code]?.[zh ? 0 : 1] || String(code)) : [];
}

export function paperValuationUnavailableLabel(zh) {
  return zh ? PAPER_VALUATION_UNAVAILABLE.zh : PAPER_VALUATION_UNAVAILABLE.en;
}

export function paperAccountStatusMeta(accountOrStatus, zh) {
  const raw =
    typeof accountOrStatus === 'string'
      ? accountOrStatus
      : accountOrStatus && typeof accountOrStatus === 'object'
        ? accountOrStatus.account_status
        : null;

  if (raw === 'active') {
    return { status: 'active', known: true, tone: 'active', label: zh ? '正常' : 'Active' };
  }
  if (raw === 'restricted') {
    return { status: 'restricted', known: true, tone: 'restricted', label: zh ? '欠息受限' : 'Restricted' };
  }
  if (raw === 'bankrupt') {
    return { status: 'bankrupt', known: true, tone: 'bankrupt', label: zh ? '破产可下海' : 'Bankrupt' };
  }
  if (raw == null || raw === '') {
    return { status: 'unknown', known: false, tone: 'unknown', label: zh ? '状态信息待更新' : 'Status pending update' };
  }
  return {
    status: String(raw),
    known: false,
    tone: 'unknown',
    label: zh ? `状态信息待更新 (${raw})` : `Status pending update (${raw})`,
  };
}

export function paperRestrictionReasonLabel(reason, zh) {
  if (reason == null || reason === '') return '';
  return RESTRICTION_REASONS[reason]?.[zh ? 0 : 1] || String(reason);
}

export function paperActionLabel(code, zh) {
  return PAPER_ACTION_LABELS[code]?.[zh ? 0 : 1] || String(code);
}

export function filterApplicableRecoveryActions(account) {
  if (!account || !Array.isArray(account.recovery_actions)) return [];
  const positions = Array.isArray(account.positions) ? account.positions : [];
  const spot = Array.isArray(account.spot) ? account.spot : [];
  const hasLong = positions.some((p) => String(p?.side || '').toUpperCase() === 'LONG');
  const hasShort = positions.some((p) => String(p?.side || '').toUpperCase() === 'SHORT');
  const hasAnySwap = positions.length > 0;
  const hasSpot = spot.length > 0;
  const hasDebt = Number(account.debt || 0) > 0;
  const hasReservedSpot =
    account.reserved_spot &&
    typeof account.reserved_spot === 'object' &&
    Object.values(account.reserved_spot).some((value) => Number(value || 0) > 0);
  const hasOpenOrders =
    (Array.isArray(account.open_orders) && account.open_orders.length > 0) ||
    Number(account.open_order_count || 0) > 0 ||
    Number(account.reserved_cash || 0) > 0 ||
    Boolean(hasReservedSpot);

  return account.recovery_actions.filter((code) => {
    if (code === 'close_long') return hasLong;
    if (code === 'close_short') return hasShort;
    if (code === 'sell') return hasSpot;
    if (code === 'reduce_margin') return hasAnySwap;
    if (code === 'cancel_order') return hasOpenOrders;
    if (code === 'repay') return hasDebt;
    if (code === 'reset') return account.can_reset === true;
    return true;
  });
}
