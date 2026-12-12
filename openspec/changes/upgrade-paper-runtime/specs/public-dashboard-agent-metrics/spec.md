## ADDED Requirements

### Requirement: Dashboard returns local agent observations
系统在请求公共看板时 SHALL 批量读取权益、收益率和白名单持仓摘要，未取得观测时保持未知。

#### Scenario: 请求公共看板
- **WHEN** 请求公共看板
- **THEN** 批量读取权益、收益率和白名单持仓摘要，未取得观测时保持未知。
