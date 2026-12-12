## ADDED Requirements

### Requirement: Idle maintenance is bounded
系统在策略账户无持仓且无订单时 SHALL 复用本地余额，不为盯盘创建行情工具。

#### Scenario: 策略账户无持仓且无订单
- **WHEN** 策略账户无持仓且无订单
- **THEN** 复用本地余额，不为盯盘创建行情工具。
