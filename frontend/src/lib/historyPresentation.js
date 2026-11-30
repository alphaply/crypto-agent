const STABLECOIN_CURRENCIES = new Set(['USDT', 'USDC', 'FDUSD', 'BUSD', 'DAI', 'TUSD', 'USD']);

export const historyNumber = (value, digits = 2) => value == null || !Number.isFinite(Number(value)) ? '—' : Number(value).toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: digits === 2 ? 2 : 0 });

export function formatCurrencyAmount(value, currency, { fee = false } = {}) {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  const code = String(currency || '').trim().toUpperCase();
  const num = Number(value);
  if (STABLECOIN_CURRENCIES.has(code)) {
    return num.toLocaleString(undefined, {
      minimumFractionDigits: 2,
      maximumFractionDigits: fee ? 4 : 2,
    });
  }
  return num.toLocaleString(undefined, {
    minimumFractionDigits: 0,
    maximumFractionDigits: 8,
  });
}

export const historyDate = (value, zh) => value ? new Date(value).toLocaleString(zh ? 'zh-CN' : 'en-GB', { hour12: false }) : '—';
export const pnlClass = value => value == null || value === 0 ? '' : value < 0 ? 'is-negative' : 'is-positive';
