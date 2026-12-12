import React, { useRef, useState } from 'react';
import { Alert, Button, InputNumber, Modal, Segmented } from 'antd';
import { api } from '../lib/api';
import { formatPaperAmount } from '../lib/paperDisplay';
import {
  newPaperPositionOperationId,
  paperPositionIntent,
  paperPositionPayload,
  parsePaperPositionRejection,
  resolvePaperPositionPermissions,
} from '../lib/paperPositionAdjustment';

export default function PaperPositionAdjustModal({
  position,
  maxLeverage,
  pendingIntents,
  zh,
  onClose,
  onCompleted,
}) {
  const label = (cn, en) => (zh ? cn : en);
  const format = (value) => formatPaperAmount(value, zh);

  const [liveState, setLiveState] = useState({
    account_status: position.account_status,
    restriction_reason: position.restriction_reason,
    interest_due: position.interest_due,
    allowed_actions: position.allowed_actions,
    recovery_actions: position.recovery_actions,
  });

  const permissions = resolvePaperPositionPermissions(liveState);
  const [action, setAction] = useState(() => permissions.defaultAction || 'reduce_margin');
  const effectiveAction = permissions.allowed.includes(action)
    ? action
    : permissions.defaultAction || action;

  const [leverage, setLeverage] = useState(position.leverage);
  const [amount, setAmount] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(null);
  const [receipt, setReceipt] = useState(null);
  const [refreshError, setRefreshError] = useState(false);
  const sending = useRef(false);

  const parsed = permissions.canAdjust
    ? paperPositionPayload(effectiveAction, leverage, amount, maxLeverage)
    : { error: 'action' };

  const descriptions = {
    set_leverage: label(
      '持仓数量和开仓价不变。基础保证金按开仓名义金额 ÷ 新杠杆重新计算，多余部分退回现金，不足部分补入；已追加的保证金保留。',
      'Quantity and entry price stay unchanged. Base margin becomes entry notional ÷ new leverage; added margin is retained.',
    ),
    add_margin: label(
      '从账户可用现金转入这笔逐仓持仓，增加保证金；持仓数量、开仓价和杠杆不变。',
      'Move available cash into this isolated position as additional margin.',
    ),
    reduce_margin: label(
      '仅可取回手动追加的保证金，退回账户现金。剩余保证金不能低于基础保证金，也不能让仓位立即达到强平条件；以服务端检查为准。',
      'Return manually added margin to cash. Remaining margin must cover base requirement and stay above liquidation.',
    ),
  };

  const submit = async () => {
    if (sending.current || !permissions.canAdjust || parsed.error || receipt) return;
    sending.current = true;
    setSubmitting(true);
    setError(null);
    const intent = paperPositionIntent(position, parsed.payload);
    let operationId = pendingIntents.current.get(intent);
    if (!operationId) {
      operationId = newPaperPositionOperationId();
      pendingIntents.current.set(intent, operationId);
    }
    let shouldRefresh = false;
    try {
      const url =
        '/mcp/paper/accounts/' +
        encodeURIComponent(position.namespace) +
        '/' +
        encodeURIComponent(position.user_id) +
        '/positions/' +
        encodeURIComponent(position.resource_id);
      const { data } = await api.post(url, { ...parsed.payload, operation_id: operationId });
      if (data.success !== true || data.status !== 'completed') {
        setError({
          uncertain: true,
          detail: data.error || data.message || label('服务端尚未确认完成。', 'The server has not confirmed completion.'),
        });
        return;
      }
      setReceipt(data);
      pendingIntents.current.delete(intent);
      shouldRefresh = true;
    } catch (err) {
      const rejected = parsePaperPositionRejection(err);
      setError({ uncertain: rejected.uncertain, detail: rejected.detail, errorCode: rejected.errorCode, action: effectiveAction });
      if (rejected.accountPatch) {
        setLiveState((prev) => ({ ...prev, ...rejected.accountPatch }));
        shouldRefresh = true;
      }
    } finally {
      sending.current = false;
      setSubmitting(false);
    }
    if (shouldRefresh) {
      try {
        await onCompleted?.();
      } catch {
        setRefreshError(true);
      }
    }
  };

  const cashChange = receipt?.cash_change;
  const receiptStatus = receipt?.account_status ?? receipt?.account?.account_status;
  const receiptInterestDue = receipt?.interest_due ?? receipt?.account?.interest_due;
  const recoveredToActive = liveState.account_status === 'restricted' && receiptStatus === 'active';
  const interestReduced =
    liveState.interest_due != null &&
    receiptInterestDue != null &&
    Number(receiptInterestDue) < Number(liveState.interest_due);

  return (
    <Modal
      open
      width={600}
      title={label('调整当前仓位', 'Adjust current position')}
      onCancel={() => {
        if (!submitting) onClose();
      }}
      closable={!submitting}
      maskClosable={!submitting}
      footer={
        receipt ? (
          <Button type="primary" onClick={onClose}>
            {label('完成', 'Done')}
          </Button>
        ) : (
          <>
            <Button disabled={submitting} onClick={onClose}>
              {label('取消', 'Cancel')}
            </Button>
            <Button
              type="primary"
              loading={submitting}
              disabled={!permissions.canAdjust || Boolean(parsed.error)}
              onClick={submit}
            >
              {error && error.action === effectiveAction
                ? label('重试此操作', 'Retry this action')
                : label('提交调整', 'Submit adjustment')}
            </Button>
          </>
        )
      }
    >
      <div className="paper-position-modal">
        <div className="paper-position-identity">
          <strong>
            {position.symbol} · {position.side === 'LONG' ? label('多', 'Long') : label('空', 'Short')}
          </strong>
          <span className="paper-cell-note">
            {position.account_name || position.user_id} · {position.user_id}
          </span>
        </div>

        <div className="paper-detail-facts">
          <div>
            <span>{receipt ? label('调整前杠杆', 'Leverage before') : label('当前杠杆', 'Current leverage')}</span>
            <strong className="paper-number">{format(position.leverage)}×</strong>
          </div>
          <div>
            <span>{receipt ? label('调整前保证金', 'Margin before') : label('当前保证金', 'Current margin')}</span>
            <strong className="paper-number">{format(position.margin)} USDT</strong>
          </div>
          <div>
            <span>{receipt ? label('调整前可用现金', 'Cash before') : label('账户可用现金', 'Available cash')}</span>
            <strong className="paper-number">{format(position.account_available_cash)} USDT</strong>
          </div>
          {liveState.interest_due != null && Number(liveState.interest_due) > 0 ? (
            <div>
              <span>{label('未清欠息', 'Interest due')}</span>
              <strong className="paper-number paper-warning">{format(liveState.interest_due)} USDT</strong>
            </div>
          ) : null}
        </div>

        {!receipt && !permissions.known ? (
          <Alert
            type="warning"
            showIcon
            title={label('状态信息待更新', 'Status pending update')}
            description={label(
              '后端未返回完整账户状态或操作权限，暂不可执行写操作。',
              'Account status or allowed actions are unavailable; write operations are disabled.',
            )}
          />
        ) : null}

        {!receipt && permissions.status === 'restricted' ? (
          <Alert
            type="warning"
            showIcon
            title={label(
              `当前账户欠息 ${format(liveState.interest_due)} USDT，处于受限态`,
              `Account restricted with ${format(liveState.interest_due)} USDT unpaid interest`,
            )}
            description={label(
              '禁止追加保证金与调整杠杆，但可减少手动追加的保证金以释放现金冲抵欠息。',
              'Adding margin and changing leverage are disabled. You may safely reduce manually added margin to release cash and offset interest due.',
            )}
          />
        ) : null}

        {!receipt && permissions.status === 'bankrupt' ? (
          <Alert
            type="error"
            showIcon
            title={label('账户已破产，禁止调整仓位', 'Account is bankrupt; position adjustments are disabled')}
          />
        ) : null}

        {!receipt ? (
          <>
            <Segmented
              block
              disabled={submitting || !permissions.canAdjust}
              value={effectiveAction}
              options={[
                {
                  value: 'set_leverage',
                  label: label('修改杠杆', 'Leverage'),
                  disabled: !permissions.allowed.includes('set_leverage'),
                },
                {
                  value: 'add_margin',
                  label: label('追加保证金', 'Add margin'),
                  disabled: !permissions.allowed.includes('add_margin'),
                },
                {
                  value: 'reduce_margin',
                  label: label('减少保证金', 'Reduce margin'),
                  disabled: !permissions.allowed.includes('reduce_margin'),
                },
              ]}
              onChange={(value) => {
                setAction(value);
                setError(null);
              }}
            />
            {permissions.canAdjust ? (
              <div className="form-field">
                <label htmlFor="paper-position-value">
                  {effectiveAction === 'set_leverage'
                    ? label('新的仓位杠杆', 'New position leverage')
                    : effectiveAction === 'add_margin'
                      ? label('追加金额 · USDT', 'Margin to add · USDT')
                      : label('减少金额 · USDT', 'Margin to reduce · USDT')}
                </label>
                {effectiveAction === 'set_leverage' ? (
                  <InputNumber
                    id="paper-position-value"
                    min={1}
                    max={maxLeverage}
                    step={1}
                    changeOnBlur={false}
                    disabled={submitting}
                    value={leverage}
                    onChange={(value) => {
                      setLeverage(value);
                      setError(null);
                    }}
                    suffix="×"
                  />
                ) : (
                  <InputNumber
                    id="paper-position-value"
                    stringMode
                    min="0.00000001"
                    step="0.00000001"
                    changeOnBlur={false}
                    disabled={submitting}
                    value={amount}
                    onChange={(value) => {
                      setAmount(value);
                      setError(null);
                    }}
                    placeholder={label('输入正数，最多 8 位小数', 'Positive amount, up to 8 decimals')}
                  />
                )}
                {parsed.error ? (
                  <span className="paper-cell-note">
                    {parsed.error === 'leverage'
                      ? label(
                          `请输入 1 至 ${format(maxLeverage)} 之间的整数杠杆。`,
                          `Enter an integer leverage between 1 and ${format(maxLeverage)}.`,
                        )
                      : label('金额须大于 0，最多 8 位小数。', 'Enter an amount above zero with at most 8 decimals.')}
                  </span>
                ) : null}
              </div>
            ) : null}
            <p className="paper-cell-note" style={{ margin: 0 }}>
              {descriptions[effectiveAction]}
            </p>
          </>
        ) : null}

        {error ? (
          <Alert
            type={error.uncertain ? 'warning' : 'error'}
            showIcon
            title={error.uncertain ? label('暂未确认操作结果', 'Result not yet confirmed') : label('调整未完成', 'Adjustment rejected')}
            description={
              <>
                <p style={{ margin: 0 }}>{error.detail}</p>
                {error.errorCode ? (
                  <Tag color={error.uncertain ? 'orange' : 'red'} style={{ marginTop: 6 }}>
                    {error.errorCode}
                  </Tag>
                ) : null}
                {error.uncertain ? (
                  <span className="paper-cell-note">
                    {label(
                      '原请求可能已经处理；重试相同参数会核对同一笔操作，不会另发一笔。',
                      'The original request may have been processed. Retrying unchanged parameters checks the same operation.',
                    )}
                  </span>
                ) : null}
              </>
            }
          />
        ) : null}

        {receipt ? (
          <>
            <Alert
              type="success"
              showIcon
              title={
                recoveredToActive
                  ? label('仓位调整已完成 · 欠息已清零，账户状态已恢复正常', 'Completed · Interest cleared, account restored to Active')
                  : interestReduced
                    ? label(
                        `仓位调整已完成 · 已冲抵部分欠息，剩余欠息 ${format(receiptInterestDue)} USDT`,
                        `Completed · Offset part of interest due, remaining ${format(receiptInterestDue)} USDT`,
                      )
                    : label('仓位调整已完成', 'Position adjustment completed')
              }
            />
            <div className="paper-position-result">
              <div>
                <span>{label('杠杆', 'Leverage')}</span>
                <strong className="paper-number">
                  {format(receipt.leverage_before)}× → {format(receipt.leverage_after)}×
                </strong>
              </div>
              <div>
                <span>{label('保证金', 'Margin')}</span>
                <strong className="paper-number">
                  {format(receipt.margin_before)} → {format(receipt.margin_after)} USDT
                </strong>
              </div>
              <div>
                <span>{label('现金变化', 'Cash change')}</span>
                <strong className={`paper-number ${cashChange > 0 ? 'paper-positive' : cashChange < 0 ? 'paper-negative' : ''}`}>
                  {cashChange > 0 ? '+' : ''}
                  {format(cashChange)} USDT
                </strong>
              </div>
              <div>
                <span>{label('调整后可用现金', 'Available cash after')}</span>
                <strong className="paper-number">{format(receipt.available_cash)} USDT</strong>
              </div>
            </div>
            {refreshError ? (
              <Alert
                type="warning"
                showIcon
                title={label('调整已完成，列表刷新失败；请稍后刷新查看。', 'Adjustment completed, but list refresh failed.')}
              />
            ) : null}
          </>
        ) : null}
      </div>
    </Modal>
  );
}
