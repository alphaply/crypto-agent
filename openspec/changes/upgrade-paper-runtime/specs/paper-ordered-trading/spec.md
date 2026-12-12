## ADDED Requirements

### Requirement: Isolated losses are bounded
系统在显式平仓报价已穿仓时 SHALL 先完成目标平仓，最多损失释放的保证金，再检查余仓。

#### Scenario: 显式平仓报价已穿仓
- **WHEN** 显式平仓报价已穿仓
- **THEN** 先完成目标平仓，最多损失释放的保证金，再检查余仓。
