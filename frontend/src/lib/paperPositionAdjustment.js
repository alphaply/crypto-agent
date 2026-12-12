const POSITION_ADJUST_ACTIONS = ['set_leverage', 'add_margin', 'reduce_margin'];
const KNOWN_ACCOUNT_STATUSES = new Set(['active', 'restricted', 'bankrupt']);

export function paperPositionPayload(action, leverage, amount, maxLeverage) {
  if (action === 'set_leverage') {
    const value = Number(leverage);
    if (leverage == null || leverage === '' || !Number.isInteger(value) || value < 1 || (maxLeverage != null && value > maxLeverage)) {
      return { error: 'leverage' };
    }
    return { payload: { action, leverage: value } };
  }
  if (!['add_margin', 'reduce_margin'].includes(action)) return { error: 'action' };
  const text = String(amount ?? '');
  if (!/^\d+(\.\d{1,8})?$/.test(text) || !Number.isFinite(Number(text)) || Number(text) <= 0) {
    return { error: 'amount' };
  }
  return { payload: { action, amount: Number(text) } };
}

export function paperPositionIntent(position, payload) {
  return JSON.stringify([position.namespace, position.user_id, position.resource_id, payload]);
}

export function newPaperPositionOperationId() {
  const random = globalThis.crypto.getRandomValues(new Uint32Array(4));
  return 'paper-position-' + Array.from(random, (value) => value.toString(16).padStart(8, '0')).join('');
}

export function resolvePaperPositionPermissions(position) {
  const status = position?.account_status;
  const rawAllowed = position?.allowed_actions;
  if (!KNOWN_ACCOUNT_STATUSES.has(status) || !Array.isArray(rawAllowed)) {
    return {
      known: false,
      status: status || 'unknown',
      allowed: [],
      canAdjust: false,
      defaultAction: null,
    };
  }
  if (status === 'bankrupt') {
    return {
      known: true,
      status: 'bankrupt',
      allowed: [],
      canAdjust: false,
      defaultAction: null,
    };
  }
  const allowedSet = new Set(rawAllowed);
  const allowed = POSITION_ADJUST_ACTIONS.filter((action) => allowedSet.has(action));
  const defaultAction =
    status === 'restricted' && allowed.includes('reduce_margin')
      ? 'reduce_margin'
      : allowed[0] || null;

  return {
    known: true,
    status,
    allowed,
    canAdjust: allowed.length > 0,
    defaultAction,
  };
}

export function parsePaperPositionRejection(err) {
  const status = err?.response?.status;
  const data = err?.response?.data;
  const detail =
    typeof data?.detail === 'string' && data.detail.trim()
      ? data.detail
      : err?.message || 'Request failed';
  const accountPatch = {};
  if (data && typeof data === 'object') {
    for (const key of [
      'account_status',
      'restriction_reason',
      'interest_due',
      'allowed_actions',
      'recovery_actions',
      'can_reset',
      'account_epoch',
    ]) {
      if (Object.prototype.hasOwnProperty.call(data, key)) {
        accountPatch[key] = data[key];
      }
    }
  }
  return {
    uncertain: !err?.response || status >= 500,
    status: status ?? null,
    errorCode: typeof data?.error_code === 'string' ? data.error_code : null,
    detail,
    accountPatch: Object.keys(accountPatch).length > 0 ? accountPatch : null,
  };
}
