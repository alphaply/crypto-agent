## ADDED Requirements

### Requirement: Accepted work wakes the scheduler
系统在成功入队或执行结束时 SHALL 唤醒领取循环，空闲保留 60 秒兜底。

#### Scenario: 成功入队或执行结束
- **WHEN** 成功入队或执行结束
- **THEN** 唤醒领取循环，空闲保留 60 秒兜底。
