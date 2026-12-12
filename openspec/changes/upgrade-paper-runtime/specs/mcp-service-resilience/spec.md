## ADDED Requirements

### Requirement: Receipt observation is revision safe
系统在未决回执出现更新版本时 SHALL 旧观察不得删除新版本工作，也不得重发交易。

#### Scenario: 未决回执出现更新版本
- **WHEN** 未决回执出现更新版本
- **THEN** 旧观察不得删除新版本工作，也不得重发交易。
