## ADDED Requirements

### Requirement: Ledger migration preserves evidence
系统在升级现存账户时 SHALL 只追加迁移，核验流水后重建状态，保留原回执，支持重跑。

#### Scenario: 升级现存账户
- **WHEN** 升级现存账户
- **THEN** 只追加迁移，核验流水后重建状态，保留原回执，支持重跑。
