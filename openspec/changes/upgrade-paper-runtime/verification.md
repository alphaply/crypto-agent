# 后端升级验证记录

基线为 `beta@f4626cb13fdff88e2179ffb2873f90ccd2d89ccb`，施工分支为 `alphaply/backend-upgrade`。最终 SHA 见交付消息，按 `git diff --name-only f4626cb HEAD` 可复核文件清单。只改后端、测试、脚本、文档和 OpenSpec，未触及前端或生产服务。根 README.md 与 .env.template 超出本工作区授权，其中旧规则和显式 RESOURCE_SAMPLE_SECONDS=3 需集成时复核。

## 交付内容

- 新增 0021–0023 幂等迁移。旧账户按锁、修订、日结证据和事件游标显式升级。真实余额与原始交易回执不重写，缺证据保留未决，禁止由查询触发修复。
- 三态准入和 20 个动作码覆盖交易、挂单、借贷、转账、调仓、管理接口和 MCP。欠息已计入现金，正净流入冲减欠息。逐仓显式平仓先结算目标，穿仓损失以本次释放保证金为限。补足资金后自动恢复不增加周期。
- 看板从同一只读快照批读本地观测及对比数据。未知估值保留 null。只输出持仓白名单。真实账户未产生完整观测前允许显示未知。
- 后台按到期和活跃对象处理，维护批次共享执行报价，订单回执按修订核验，策略空闲避免建行情客户端。队列事件唤醒，保留定时兜底和活跃保护检查。

## 环境与迁移

macOS arm64，uv 冻结依赖，CPython 3.14.10，隔离 PostgreSQL 17.12。首轮使用本地 Docker 服务 55449，后续采用本地原生服务 55450。TEST_POSTGRES_URL 指向可丢弃测试库，pytest 夹具隔离 schema。CLI 的 DATABASE_URL 指向独立测试库。部分批次有 LangChain 的 Pydantic V1 与 Python 3.14 兼容警告。

```sh
uv sync --frozen
uv run --frozen python -m backend.storage.migrate
uv run --frozen python -m backend.storage.migrate --check
uv run --frozen python -m backend.mcp.paper_upgrade --drain
```

空库完整安装至 0023，检查 ready，未决 0。开发中与最终测试库分别执行。0020 存量夹具校验旧校验和、重复迁移、重复执行 DDL、按页中断恢复、重跑事件唯一、原回执 MD5、直接修改事件后的投影失效及重建。未对生产数据执行迁移或切换。

## 测试命令与结果

以下为执行顺序分组，重复运行单独标注。所有命令使用隔离环境，未读取真实交易凭据。初测中的失败数保留，不能将不同批次通过数相加。

| 命令 | 结果 |
|---|---|
| `uv run --frozen pytest tests/test_postgres_migrations.py -q` | 14 通过 |
| `uv run --frozen pytest tests/test_paper*.py tests/test_mcp_paper.py -q` | 初测 193 通过、36 失败，涉及旧二态、历史读取行为及施工中改动 |
| `uv run --frozen pytest tests -q` | 施工中全量 2961 通过、237 失败、18 跳过、41 错误，另 28 个子测试通过 |
| `uv run --frozen pytest tests/test_background_receipts.py tests/test_scheduler*.py tests/test_protection_scan.py tests/test_protection_integration.py tests/test_management_scheduler.py tests/test_resource_diagnostics.py tests/test_execution_stream_metrics.py tests/test_dashboard*.py tests/test_mcp_canonical_catalog.py tests/test_mcp_tool*.py --tb=short -q` | 155 通过、3 失败，旧工具描述和调度时钟替身，退出时有 PythonFinalizationError |
| `uv run --frozen pytest tests/test_paper*.py tests/test_mcp_paper.py tests/test_mcp_canonical_catalog.py tests/test_scheduler*.py --tb=short -q` | 270 通过、1 失败，修改旧行情调用计数断言后复测 |
| `uv run --frozen pytest tests --collect-only -q` | 当时收集 3271 项 |
| `uv run --frozen pytest tests --tb=line -rfs -q` | 首次因 stats_service 缩进导致 15 个收集错误。修复重跑后 3066 通过、182 失败、18 跳过、1 个清理错误，另 28 个子测试通过 |
| `PAPER_VISUAL_OUTPUT=/tmp/c6-paper-visual.json uv run --frozen pytest -q tests/test_paper_visual_contract.py tests/test_dashboard_agent_metrics.py tests/test_paper_negative_close.py --tb=short` | 首次同一缩进问题引起 2 个收集错误，修复后 11 通过。最终导出见下文 |
| `uv run --frozen pytest tests/test_paper_restricted_lifecycle.py tests/test_paper_maintenance_cpu.py tests/test_mcp_paper.py --tb=short -q` | 26 通过 |
| `uv run --frozen pytest tests/test_paper*.py tests/test_mcp_paper.py tests/test_mcp_canonical_catalog.py tests/test_background_receipts.py --tb=short -q` | 首次 SQL 字符串引号引起 17 个收集错误，修复后 273 通过 |
| `uv run --frozen pytest tests/test_paper_interest_bankruptcy.py tests/test_paper_binance_scope.py tests/test_paper_maintenance_cpu.py tests/test_background_receipts.py tests/test_paper_ordered_batch.py --tb=short -q` | 92 通过、1 失败，历史来源 drain 仍有 5 项未决 |
| `uv run --frozen pytest tests/test_paper_binance_scope.py -k original_cycle --tb=short -q` | 独立复测 3 通过，31 未选，后续完整专项亦覆盖 |
| `uv run --frozen pytest tests/test_paper_work_migration.py tests/test_paper_admin_contract.py --tb=short -q` | 4 通过 |
| `uv run --frozen pytest tests/test_paper*.py tests/test_decouple_margin_fee_and_bankruptcy.py tests/test_mcp_paper.py tests/test_mcp_canonical_catalog.py tests/test_mcp_tool*.py tests/test_postgres_migrations.py tests/test_background_receipts.py tests/test_scheduler*.py tests/test_protection_scan.py tests/test_protection_integration.py tests/test_management_scheduler.py tests/test_resource_diagnostics.py tests/test_execution_stream_metrics.py tests/test_dashboard*.py --tb=short -q` | 430 通过 |
| `uv run --frozen pytest tests/test_paper_work_migration.py tests/test_paper_ordered_batch.py tests/test_paper_visual_contract.py tests/test_paper_maintenance_cpu.py --tb=short -q` | 38 通过 |
| `.venv/bin/python -m compileall -q backend tests` | 早期通过，中途发现 paper.py 引号错误并修复 |
| `.venv/bin/python -m compileall -q backend tests scripts/benchmark_paper_maintenance.py` | 通过 |
| `OPENSPEC_TELEMETRY=0 npx --yes @fission-ai/openspec validate upgrade-paper-runtime --strict` | 通过 |

### 全量失败对照

在独立导出的 beta 后端、脚本和测试副本中，用同一 Python 环境运行全量失败节点名列表。下列 @ 文件是本机 pytest 参数文件，含测试节点名，不属于发布包。

| 命令 | 结果 |
|---|---|
| `python -m pytest @/tmp/c6baseline-cases --tb=line -q` | 第一次按空格切分导致参数化测试名不完整，未执行 |
| `python -m pytest @/tmp/c6baseline-cases2 --tb=line -q` | beta 中 161 失败、29 通过、1 个清理错误 |
| `python -m pytest @/tmp/c6delta --tb=line -q` | 用完整节点名在 beta 补对照 22 项，13 失败、9 通过 |
| `uv run --frozen pytest @/tmp/c6delta2 tests/test_background_capacity_lifecycle.py::test_stream_rotation_retains_physical_worker_and_byte_commitment tests/test_execution_stream_metrics.py --tb=short -q` | 一条测试已改名，未执行 |
| `uv run --frozen pytest @/tmp/c6delta3 tests/test_background_capacity_lifecycle.py::test_stream_rotation_retains_physical_worker_and_byte_commitment tests/test_execution_stream_metrics.py --tb=short -q` | 更新节点名后在本分支复测，15 通过 |

182 个失败中 173 个同名用例在 beta 也失败，覆盖实盘接管、授权、上下文、提示词及资源假设等。相同节点名不能证明根因完全相同。其余 9 项在本分支单独复测全部通过，包含改成显式升级的旧破产断言、编辑期间子进程导入失败和导出超时。清理错误为 test_configuration_headers_support_empty_postgresql_baseline 的 PostgreSQL 锁等待超时，beta 同名用例也有清理错误。跳过项为 15 项 PowerShell、1 项 Linux 限制、1 项重复锁场景和 1 项 Chromium 依赖。未修改无关实盘授权逻辑，全量仍未达到全绿，集成时需复跑。

## 最终专项和联调

```sh
uv run --frozen pytest tests/test_paper*.py tests/test_decouple_margin_fee_and_bankruptcy.py tests/test_mcp_paper.py tests/test_mcp_canonical_catalog.py tests/test_mcp_tool*.py tests/test_postgres_migrations.py tests/test_background_receipts.py tests/test_scheduler*.py tests/test_protection_scan.py tests/test_protection_integration.py tests/test_management_scheduler.py tests/test_resource_diagnostics.py tests/test_execution_stream_metrics.py tests/test_dashboard*.py tests/test_background_capacity_lifecycle.py::test_stream_rotation_retains_physical_worker_and_byte_commitment --tb=short -q
PAPER_VISUAL_OUTPUT=/tmp/c6-paper-visual.json uv run --frozen pytest -q tests/test_paper_visual_contract.py tests/test_dashboard_agent_metrics.py tests/test_paper_negative_close.py --tb=short
```

最终专项 **432 通过**，耗时 81.37 秒。加强无价格断言后再次导出 **11 通过**。Ruff 检查变更的后端与脚本 F821/F811 通过，测试 F821 通过。将 F811 直接用于测试时有 117 项 pytest 同名 fixture 形参告警，保留项目的 fixture 导入方式。git diff --check 和 OpenSpec 严格校验通过。

离线 JSON 为本机 `/tmp/c6-paper-visual.json`，通过真实路由、隔离账本和模拟行情生成，公共看板使用模拟任务概览与真实数据库批读。paper-mixed 全量三态分别为 2、1、2，欠息 14，前两户为 1、1、0，欠息 7。paper-adjust 包含拒绝加保证金、释放 4/3 和破产收款清欠、归零、转正。paper-processing、dashboard-mixed、signed-out 覆盖未完成、兼容缺键、持仓缺价格和未登录。未执行浏览器或改动前端。阶段 4 核验三种尺寸、双主题、双语言以及本人资格和管理端无重置入口。

## 性能核验

在数据库事务中分别写入 5 万条活跃关系、结息任务和回执工作，ANALYZE 后执行 EXPLAIN (ANALYZE, BUFFERS)，最后回滚。以下是一次本地查询结果，不代替生产容量测试。

| 查询 | 命中索引 | 行数 | 共享缓存命中 | 执行时间 |
|---|---|---:|---:|---:|
| 活跃关系 storage_id > 25000 | paper_active_instruments_storage_id_key | 513 | 11 | 0.056 ms |
| 到期 finance 且无 upgrade | paper_due | 10 | 7 | 0.017 ms |
| 到期 trade 回执 | receipt_due | 10 | 3 | 0.007 ms |

对照测试在 beta 导出副本和本分支各自隔离的 PostgreSQL 数据库并行运行。首次启动因驱动连接串格式不匹配退出，改用 PostgreSQL URL 后重启。下列命令中的脚本使用本分支绝对路径，PYTHONPATH 指向各自代码目录。每组 10 个合成账户，间隔 15 秒运行 600 秒。活跃组每户一笔同标的合约，行情恒定。计数从初始化账户后开始，execute 是 psycopg.Connection.execute 调用次数，CPU 为 Python 进程耗时。应用在测试启动时加载，运行中的后续代码整理未热加载。

```sh
PYTHONPATH=. python "$script"
PYTHONPATH=. python "$script" --active
```

| 版本与负载 | 轮数 | CPU 秒 | execute 次数 | 账户写入 | 报价 | 计划读取 | 处理标的 | 最慢轮次秒 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| beta空闲 | 40 | 1.0112 | 13980 | 400 | 0 | 40 | 0 | 0.0863 |
| beta持仓 | 40 | 1.1609 | 24668 | 800 | 400 | 400 | 400 | 0.0831 |
| 升级版空闲 | 40 | 0.2392 | 1854 | 0 | 0 | 40 | 0 | 0.0261 |
| 升级版持仓 | 40 | 0.3963 | 6086 | 0 | 40 | 40 | 400 | 0.0394 |

仅测 Paper 维护。调度队列、保护和成交流由假时钟及事件测试覆盖，未进行真实交易所负载、进程级联合压测和线上积压延迟采样。阶段 4 应在目标配置下补测，并在升级前备份、停写、完成账户证据核验后再安排切换。未发生生产写入。

## 文件清单

```text
backend/app/core/scheduler.py
backend/app/services/dashboard_observations.py
backend/app/services/dashboard_read_model.py
backend/app/services/dashboard_service.py
backend/app/services/news_triggers.py
backend/app/services/public_service.py
backend/app/services/spot_history_service.py
backend/app/services/stats_service.py
backend/database/__init__.py
backend/database/mock.py
backend/mcp/canonical_tools.py
backend/mcp/formatters.py
backend/mcp/management.py
backend/mcp/paper.py
backend/mcp/paper_advanced_tools.py
backend/mcp/paper_api.py
backend/mcp/paper_batch.py
backend/mcp/paper_competition.py
backend/mcp/paper_invocation.py
backend/mcp/paper_lifecycle.py
backend/mcp/paper_orders.py
backend/mcp/paper_policy.py
backend/mcp/paper_positions.py
backend/mcp/paper_statistics.py
backend/mcp/paper_storage.py
backend/mcp/paper_tools.py
backend/mcp/paper_upgrade.py
backend/mcp/paper_work.py
backend/mcp/spot_orders.py
backend/mcp/tools.py
backend/storage/migrations/0021_paper_lifecycle_work.sql
backend/storage/migrations/0022_runtime_due_work.sql
backend/storage/migrations/0023_dashboard_position_observations.sql
backend/utils/background_receipts.py
backend/utils/execution_stream.py
backend/utils/market_data.py
backend/utils/position_protection.py
backend/utils/protection_scan.py
backend/utils/resource_diagnostics.py
backend/utils/runtime_capacity.py
backend/utils/trade_operations.py
backend/utils/trade_summary.py
docs/DASHBOARD_REFRESH.md
docs/DEPLOYMENT_GUIDE.md
docs/DURABLE_AGENT_QUEUE.md
docs/MCP.md
docs/PAPER_ACCOUNT_LIFECYCLE.md
docs/POSTGRES_ACCEPTANCE.md
docs/POSTGRES_SCHEMA.md
docs/QQBOT_PAPER_MCP.md
docs/RESOURCE_DIAGNOSTICS.md
docs/RUNTIME_CAPACITY.md
docs/TRADE_RECEIPTS_AND_RECOVERY.md
docs/WORKBENCH.md
docs/qqbot/qqbot-paper-package.zip
docs/qqbot/qqbot-paper-trading/SKILL.md
docs/qqbot/qqbot-paper-trading/SKILL.zip
docs/qqbot/人格prompt.txt
docs/qqbot/自主交易定时任务.txt
openspec/changes/upgrade-paper-runtime/design.md
openspec/changes/upgrade-paper-runtime/proposal.md
openspec/changes/upgrade-paper-runtime/specs/durable-agent-queue/spec.md
openspec/changes/upgrade-paper-runtime/specs/mcp-service-resilience/spec.md
openspec/changes/upgrade-paper-runtime/specs/model-tool-catalog/spec.md
openspec/changes/upgrade-paper-runtime/specs/paper-account-lifecycle/spec.md
openspec/changes/upgrade-paper-runtime/specs/paper-binance-scope/spec.md
openspec/changes/upgrade-paper-runtime/specs/paper-ordered-trading/spec.md
openspec/changes/upgrade-paper-runtime/specs/postgresql-storage/spec.md
openspec/changes/upgrade-paper-runtime/specs/public-dashboard-agent-metrics/spec.md
openspec/changes/upgrade-paper-runtime/specs/qqbot-autonomous-trading/spec.md
openspec/changes/upgrade-paper-runtime/specs/runtime-resource-capacity/spec.md
openspec/changes/upgrade-paper-runtime/specs/tool-receipt-presentation/spec.md
openspec/changes/upgrade-paper-runtime/specs/trading-tool-contracts/spec.md
openspec/changes/upgrade-paper-runtime/tasks.md
openspec/changes/upgrade-paper-runtime/verification.md
openspec/specs/paper-account-lifecycle/spec.md
openspec/specs/paper-ordered-trading/spec.md
scripts/benchmark_paper_maintenance.py
tests/test_background_receipts.py
tests/test_dashboard_agent_metrics.py
tests/test_decouple_margin_fee_and_bankruptcy.py
tests/test_execution_stream_metrics.py
tests/test_mcp_canonical_catalog.py
tests/test_mcp_paper.py
tests/test_paper_account_lifecycle.py
tests/test_paper_admin_contract.py
tests/test_paper_binance_scope.py
tests/test_paper_interest_bankruptcy.py
tests/test_paper_maintenance_cpu.py
tests/test_paper_negative_close.py
tests/test_paper_position_management.py
tests/test_paper_restricted_lifecycle.py
tests/test_paper_transfer_receipts.py
tests/test_paper_valuation_performance.py
tests/test_paper_visual_contract.py
tests/test_paper_work_migration.py
tests/test_scheduler_cpu_optimizations.py
tests/test_scheduler_runtime_regressions.py
```
