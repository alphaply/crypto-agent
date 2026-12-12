## ADDED Requirements

### Requirement: Interest shortfall permits recovery
系统在仍有仓位且实际现金不足以付息时 SHALL 扣足利息并记录欠息，保留退出能力。空仓且已核实净值非正时破产，清欠且净值转正自动恢复。

#### Scenario: 仍有仓位且实际现金不足以付息
- **WHEN** 仍有仓位且实际现金不足以付息
- **THEN** 扣足利息并记录欠息，保留退出能力。空仓且已核实净值非正时破产，清欠且净值转正自动恢复。
