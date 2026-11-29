import test from 'node:test';
import assert from 'node:assert/strict';
import { tradeReceiptRows } from '../src/lib/toolReceipt.js';

test('protect receipts render whole-position quantity as all even on legacy receipts', () => {
  const [explicitAll] = tradeReceiptRows(
    { action: 'protect', status: 'completed', symbol: 'BTC/USDT:USDT', side: 'LONG', stop_loss: 90, quantity_mode: 'all' },
    { toolName: 'trade', request: { action: 'protect', side: 'LONG', stop_loss: 90, reason: '止损' } },
  );
  assert.equal(explicitAll.amount, 'all');

  const [legacyProtect] = tradeReceiptRows(
    { action: 'protect', status: 'completed', symbol: 'BTC/USDT:USDT', side: 'LONG', stop_loss: 90 },
    { toolName: 'trade', request: { action: 'protect', side: 'LONG', stop_loss: 90, reason: '止损' } },
  );
  assert.equal(legacyProtect.amount, 'all');
});
