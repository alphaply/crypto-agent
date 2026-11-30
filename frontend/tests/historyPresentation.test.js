import test from 'node:test';
import assert from 'node:assert/strict';
import { formatCurrencyAmount } from '../src/lib/historyPresentation.js';

test('formatCurrencyAmount formats stablecoin PnL to 2 decimals and fees to 2-4 decimals', () => {
  assert.equal(formatCurrencyAmount(-1.234567890001, 'USDT'), '-1.23');
  assert.equal(formatCurrencyAmount(12, 'USDT'), '12.00');
  assert.equal(formatCurrencyAmount(0.00424, 'USDT', { fee: true }), '0.0042');
  assert.equal(formatCurrencyAmount(1.25, 'USDT', { fee: true }), '1.25');
  assert.equal(formatCurrencyAmount(0.00012345, 'BNB', { fee: true }), '0.00012345');
  assert.equal(formatCurrencyAmount(null, 'USDT'), '—');
  assert.equal(formatCurrencyAmount(Number.NaN, 'USDT'), '—');
});
