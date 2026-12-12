# paper-account-lifecycle Specification

## Purpose

为同一 Paper 服务中的用户与机器人建立可审计的账户资金生命周期，覆盖互转、后台统一借贷与每日利息，以及欠息受限、空仓破产与补款恢复、用户主动重置和按账户周期计算的收益率及累计下海榜单。

## Requirements

### Requirement: Transfers move available USDT between authorized accounts
系统 SHALL 支持同 namespace 已开户账户间 USDT 转账，包括用户互转、用户与 bot 双向转账和 bot 用自有资金主动接济。付款身份 SHALL 来自可信授权，收款身份 SHALL 使用稳定账户标识，不凭昵称或正文自称获得付款权限。借来的可用资金 SHALL 可以转出，债务仍归原借款账户。

#### Scenario: Bot helps a user from its own account
- **WHEN** bot 自主决定向已明确身份的用户转账且自有账户有足够可用现金
- **THEN** 从 bot 账户扣款并向该用户入账，不扣其他用户资金，双方可核对同一转账事实

#### Scenario: User transfers borrowed funds to another account
- **WHEN** 用户将借来的可用 USDT 转给另一用户或 bot
- **THEN** 转账可成功，借款本金与利息责任保留在付款账户，不转移债务

### Requirement: Transfers validate amounts and commit once
转账金额 SHALL 为符合现有 USDT 精度的有限正数，不超过付款账户扣除预留后的可用现金。双账户资金变化、事件和操作回执 SHALL 原子提交；相同操作身份的重试 SHALL 不重复扣款或入账，改变意图复用身份 SHALL 拒绝。转账回执 SHALL 清楚显示完整付款/收款身份、USDT 金额、转后可用现金及挂单占用，并透传适用的付息提醒。提交 SHALL 复核付款账户周期，等待期间发生下海重置的旧意图不得动用新周期资金；已完成转账重试仍返回原回执。

#### Scenario: Malformed or negative amount is submitted
- **WHEN** 金额为负数、零、NaN、Infinity、布尔值或超出支持精度
- **THEN** 写入前拒绝，双方余额均不改变，不出现负金额反向扣收款人资金

#### Scenario: Concurrent transfers exceed available funds
- **WHEN** 同一付款账户并发转账或同时下单，合计金额超过可用余额
- **THEN** 提交时重新核验资金承诺，不透支；重试已完成的转账只返回原结果

### Requirement: Bank rules are configured centrally
管理员 SHALL 在后台统一设置借款开关、额度和日利率，机器人上下文及银行工具说明 SHALL 使用实际配置。关闭借款 SHALL 阻止新增贷款，不抹除已有债务、利息或已保存的借还款事实。

#### Scenario: Administrator updates bank policy
- **WHEN** 后台修改借款开关、额度或日利率并保存
- **THEN** 后续银行操作与工具上下文按已保存规则执行，不再固定宣称零利息

### Requirement: Daily interest uses principal and effective rates
系统 SHALL 对未还本金按单利计息，北京时间每日 00:00 收取上一日利息，借还款及首日按实际持续时长折算。日利率修改 SHALL 从修改时生效，结算 SHALL 保留期间适用利率，不追改已产生利息。扣息 SHALL 可以使现金为负，负现金本身不作为复利本金。

#### Scenario: Interest exceeds actual cash
- **WHEN** 到期利息为 10U，账户现金只有 3U 且无其他预留
- **THEN** 完整扣收 10U，现金成为 -7U，记录欠息 7U，有仓受限，已核验空仓且净权益非正则破产，不以余额不足跳过或减免利息

#### Scenario: Settlement retries or service restarts
- **WHEN** 同一计息期间重复执行结算，或服务重启后处理尚未结算期间
- **THEN** 每段实际借款时长仅计息一次，保留已发生借还款和调息边界，不重复扣息或漏计欠缺期间

### Requirement: Entry orders carry advisory interest cash reminders
账户仍有借款计息或已累计未结利息时，QQBot SHALL 在开仓、增加入场挂单资金占用前提醒留出未占用 USDT 现金付息，并在成功开仓、入场挂单或入场改单回报中带出服务端付息提醒。系统 SHALL 在余额查询的 balances.interest_reserve 与对应成功金融回执的 interest_reserve 中提供后台实际日利率、完整一天估算、下次零点预计扣息、已到期未扣利息、合计预计所需现金、可用现金、预计缺口与结息时间。提醒 SHALL 仅为资金安排建议，不额外冻结资金、拒绝订单、要求再次确认或修改用户明确的下单数量。

#### Scenario: Entry spends cash needed for interest
- **WHEN** 用户明确指定开仓数量且下单通过原有资金检查，操作后未占用现金低于预计付息需求
- **THEN** 按原数量执行并在回报中提醒现金缺口，不将提醒升级为新增拒单或强制预留规则；挂单占用和仓位保证金不算未占用现金

#### Scenario: First-day estimate and paid principal retain accrued interest
- **WHEN** 账户首次借款不足一天，或当日还清本金但仍有已累计未结利息
- **THEN** 下次预计扣息按实际时段与有效利率计算，完整一天估算单独标明，不冒充首日实际利息；仍有未结利息时继续提醒

#### Scenario: Balance reminder precedes delayed maintenance
- **WHEN** 查询账户时后台尚未结算到当前时间，期间可能跨越日界或发生调息
- **THEN** 只读计算历史待扣与下次零点预计利息，保留各段有效利率和结算精度，不改变现金、破产状态或订单；next_settlement_at 指向当前时间之后的下次北京时间零点

#### Scenario: Account has no interest burden
- **WHEN** 账户既无正在产生的借款利息，也无已累计未结利息
- **THEN** balances.interest_reserve 为 null，交易回报不附加付息提醒

### Requirement: Financial actions follow the current account state
系统 SHALL 按实际现金计欠，不因挂单预留判欠。以服务端 allowed_actions 为准。active 可正常交易。restricted 暂停入场挂单，禁止开仓、买入、增加保证金、调整已有仓位杠杆、新借款或转出，可退出、保护、撤单、合规减保证金、按可用现金还款和收款。bankrupt 仅可收款、撤单、按可用现金还款或在 can_reset=true 时由本人明确下海。

#### Scenario: Interest shortage while holding assets
- **WHEN** 有仓且实际现金 3U 到期扣息 10U
- **THEN** 现金为 −7U，欠息为 7U，可平仓，禁止新入场

#### Scenario: Bankrupt recipient recovers
- **WHEN** 已核验空仓且净资产非正的账户收款
- **THEN** 欠息清零且净资产严格转正时自动恢复，保留周期和下海次数

### Requirement: Historical correction requires complete evidence
系统 SHALL 在账户锁内核验本周期证据。历史账户由升级任务核验本周期日结键、现金流水与收款证据。只重建欠息及状态，保留原资金、本金、已付利息、仓位、挂单、周期、下海次数和回执。证据不完整时保留待核验，禁止由查询触发修复或重置。

#### Scenario: An ambiguous legacy account is read
- **WHEN** 结息流水缺失
- **THEN** 不从现金余额猜测欠息或授权下海，升级报告未决

### Requirement: Reset requires the bankrupt user to initiate xiahai
破产用户 SHALL 通过可信本人身份主动说“下海”触发账户重置，bot SHALL 不主动邀请、不自动执行、不因引用或他人消息代为重置。非破产账户及 bot 自有账户 SHALL 不适用此重置流程；重复请求 SHALL 不多发资金或重复增加次数。

#### Scenario: User explicitly requests reset
- **WHEN** 破产用户在本人可信消息中明确要求下海
- **THEN** 执行一次自己的账户重置，累计下海次数增加一次，不再要求该用户额外申请后台审批

#### Scenario: No reset request has been made
- **WHEN** 账户已经破产，但用户仅聊天、询问状态或收到转账
- **THEN** 按到账金额复核恢复条件，不由 bot 发起下海邀请或自动重置

### Requirement: Reset starts a clean account cycle and retains audit history
下海重置 SHALL 原子清理本周期仓位、库存、挂单与预留，清零债务、负现金及本轮收益，按后台当前开户配置恢复资金与账户参数并开始新周期。历史交易、转账、利息、重置审计及累计下海次数 SHALL 保留；次数 SHALL 不限额。新周期 SHALL 清除旧 bankruptcy_reason，旧破产原因继续保留在原审计历史。旧订单及旧操作重试 SHALL 不改变新周期。

#### Scenario: Account resets with negative cash and open orders
- **WHEN** 破产账户持有负现金、债务及未成交挂单并成功下海
- **THEN** 新周期为配置的初始账户状态、收益率为零、无旧仓位及挂单，历史证据仍可查，下海次数在后台可见

### Requirement: Leaderboards show current cycle returns and lifetime resets
公开排行榜 SHALL 提供交易收益率榜和下海次数榜，分别按本轮真实收益率、累计下海次数降序排列，沿用既有参赛可见性及隐私约束。交易收益 SHALL 排除转账和重置补款，计入手续费与利息；下海 SHALL 重置本轮收益率，不清除累计次数。不再以绝对盈利金额作为榜单排名指标。

#### Scenario: Reset trader earns a new return
- **WHEN** 用户初始 10000U 亏光，下海恢复 10000U 后交易净赚 2000U，期间无其他资金变化
- **THEN** 本轮交易榜收益率为 +20%，不累计旧轮亏损；下海榜保留累计次数

#### Scenario: Transfers do not manufacture trading gains
- **WHEN** 用户之间或用户与 bot 互转资金而无行情及交易损益变化
- **THEN** 转账金额不成为收款方交易利润或付款方交易亏损，沿用资本调整计分规则；利息支出仍计入本轮损益
