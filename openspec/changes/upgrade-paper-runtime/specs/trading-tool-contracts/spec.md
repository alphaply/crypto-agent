## ADDED Requirements

### Requirement: Paper rejects disallowed actions consistently
系统在受限账户尝试开仓时 SHALL 返回 paper_account_restricted 和补足指引。

#### Scenario: 受限账户尝试开仓
- **WHEN** 受限账户尝试开仓
- **THEN** 返回 paper_account_restricted 和补足指引。
