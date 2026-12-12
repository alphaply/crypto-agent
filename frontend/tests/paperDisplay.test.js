import test from 'node:test';
import assert from 'node:assert/strict';
import {
  PAPER_ACCOUNT_RULES,
  filterApplicableRecoveryActions,
  formatPaperAmount,
  paperAccountStatusMeta,
  paperActionLabel,
  paperRestrictionReasonLabel,
  paperValuationReasons,
  paperValuationUnavailableLabel,
} from '../src/lib/paperDisplay.js';

test('valuation explanations use the server reasons and preserve unrecognized codes', () => {
  const account = { completeness: { reason_codes: ['paper_performance_scan_incomplete', 'future_reason'] } };
  assert.deepEqual(paperValuationReasons(account, true), ['历史交易记录尚未扫描完毕。', 'future_reason']);
  assert.deepEqual(paperValuationReasons(account, false), ['The historical trade scan is not complete yet.', 'future_reason']);
  assert.deepEqual(paperValuationReasons({ valuation_status: 'incomplete' }, true), []);
});

test('unknown valuation values stay unavailable rather than appearing as zero', () => {
  for (const value of [null, undefined, '', true, 'unavailable', Infinity]) {
    assert.equal(formatPaperAmount(value, true), '—');
  }
  assert.equal(formatPaperAmount(0, true), '0');
  assert.equal(paperValuationUnavailableLabel(true), '估值未知');
  assert.equal(paperValuationUnavailableLabel(false), 'Valuation unavailable');
});

test('three-state account status mapping never treats missing or unknown status as active', () => {
  assert.deepEqual(paperAccountStatusMeta({ account_status: 'active' }, true), {
    status: 'active',
    known: true,
    tone: 'active',
    label: '正常',
  });
  assert.deepEqual(paperAccountStatusMeta({ account_status: 'restricted' }, true), {
    status: 'restricted',
    known: true,
    tone: 'restricted',
    label: '欠息受限',
  });
  assert.deepEqual(paperAccountStatusMeta({ account_status: 'bankrupt' }, true), {
    status: 'bankrupt',
    known: true,
    tone: 'bankrupt',
    label: '破产可下海',
  });
  const missing = paperAccountStatusMeta({}, true);
  assert.equal(missing.known, false);
  assert.equal(missing.tone, 'unknown');
  assert.equal(missing.label, '状态信息待更新');

  const future = paperAccountStatusMeta({ account_status: 'suspended_v9' }, false);
  assert.equal(future.known, false);
  assert.equal(future.status, 'suspended_v9');
  assert.match(future.label, /suspended_v9/);
});

test('restriction reason codes and action codes map cleanly in Chinese and English', () => {
  assert.equal(paperRestrictionReasonLabel('interest_due', true), '未清欠息');
  assert.equal(paperRestrictionReasonLabel('interest_due', false), 'Unpaid interest');
  assert.equal(paperRestrictionReasonLabel('nonpositive_net_equity', true), '空仓且净资产不大于零');
  assert.equal(paperRestrictionReasonLabel(null, true), '');
  assert.equal(paperActionLabel('reduce_margin', true), '减少保证金');
  assert.equal(paperActionLabel('receive_transfer', false), 'Receive transfer');
});

test('recovery actions are filtered by actual holdings, debt, open orders, and can_reset', () => {
  const restrictedAccount = {
    account_status: 'restricted',
    positions: [{ side: 'LONG', symbol: 'BTC/USDT:USDT' }],
    spot: [],
    reserved_cash: 0,
    debt: 1000,
    can_reset: false,
    recovery_actions: ['close_long', 'close_short', 'sell', 'reduce_margin', 'receive_transfer', 'cancel_order', 'repay'],
  };
  assert.deepEqual(filterApplicableRecoveryActions(restrictedAccount), [
    'close_long',
    'reduce_margin',
    'receive_transfer',
    'repay',
  ]);

  const bankruptBot = {
    account_status: 'bankrupt',
    positions: [],
    spot: [],
    reserved_cash: 50,
    debt: 0,
    can_reset: false,
    recovery_actions: ['receive_transfer', 'cancel_order', 'repay', 'reset'],
  };
  assert.deepEqual(filterApplicableRecoveryActions(bankruptBot), ['receive_transfer', 'cancel_order']);

  const bankruptOwner = { ...bankruptBot, can_reset: true };
  assert.deepEqual(filterApplicableRecoveryActions(bankruptOwner), ['receive_transfer', 'cancel_order', 'reset']);
});

test('account rules text matches finalized bilingual contract verbatim', () => {
  assert.match(PAPER_ACCOUNT_RULES.zh, /北京时间每日零点按未还本金分段计单利/);
  assert.match(PAPER_ACCOUNT_RULES.zh, /仅破产用户本人可通过 QQBot\/MCP 明确发起下海重置。$/);
  assert.match(PAPER_ACCOUNT_RULES.en, /Simple interest on outstanding principal is settled daily at midnight Beijing time/);
  assert.match(PAPER_ACCOUNT_RULES.en, /Only the bankrupt account owner may explicitly request a reset through QQBot\/MCP\.$/);
});
