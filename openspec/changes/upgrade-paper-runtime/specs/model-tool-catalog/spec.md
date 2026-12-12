## ADDED Requirements

### Requirement: Account capabilities are explicit
系统在只读密钥查询账户时 SHALL 返回三态和欠息，allowed_actions 为空。

#### Scenario: 只读密钥查询账户
- **WHEN** 只读密钥查询账户
- **THEN** 返回三态和欠息，allowed_actions 为空。
