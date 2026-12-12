## ADDED Requirements

### Requirement: Origin proofs are revision bound
系统在来源版本与证明不符时 SHALL 保留未核验状态并由后台推进证据，不在读请求中反复重建。

#### Scenario: 来源版本与证明不符
- **WHEN** 来源版本与证明不符
- **THEN** 保留未核验状态并由后台推进证据，不在读请求中反复重建。
