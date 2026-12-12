## ADDED Requirements

### Requirement: QQBot follows recovery permissions
系统在账户受限时 SHALL 只使用授权动作，不主动发起下海。

#### Scenario: 账户受限
- **WHEN** 账户受限
- **THEN** 只使用授权动作，不主动发起下海。
