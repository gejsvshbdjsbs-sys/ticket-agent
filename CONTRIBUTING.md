# 开发与交付约定

本约定用于 V1.1 迭代。当前参与方式为用户负责业务决策、验收与合并，AI 协助设计、实现、自测和审查。独立评审须由另一位评审者或独立上下文完成，并记录实际结论。

## 一个任务的完整流程

任务单 → 设计确认 → 任务分支 → 实现与自测 → 独立评审 → 业务验收 → 合入集成分支。

看板状态采用 Backlog、Ready、In Progress、Review、Testing、Done。未完成的评审、远程检查和验收分别保留待办状态。

## 任务入口

- 记录任务编号、背景、目标、范围和验收条件。
- 列出权限、数据归属、状态、重复/并发、失败恢复和旧数据方面的适用规则。
- 指明现有接口、业务函数、前端及脚本等调用方。
- 技术细节优先沿用项目约定；影响业务行为的假设写入任务单，由业务负责人核对。
- 重要的数据、接口、权限、架构和迁移变更补充设计记录。ADR 用于有取舍的关键决策。
- 发现的新需求进入待梳理清单，确认范围后再纳入当前任务。

## 分支与提交

- V1.0 基线为 `v1.0.0`，本轮集成分支为 `develop/v1.1`。
- 从集成分支创建短任务分支，例如 `chore/ENG-001-workflow`、`feat/DEV-002-example`、`fix/BUG-003-example`。
- 一份变更围绕一个明确任务，包含相关实现、有效测试和受影响说明。
- 提交信息包含任务编号，例如 `chore(ENG-001): add engineering workflow and checks`。
- 合并前核对需求、差异、检查结果和评审记录。用户作最终合并决定。
- 合并后记录提交编号并更新任务状态；版本验收后再标记发布标签。

## AI 开发任务输入

```text
任务编号与任务单位置：
当前阶段和任务分支：
需求、接口和数据约定：
需要复用的代码和相关调用方：
验收条件与重要边界：
实现、测试和文档交付范围：
实际运行的检查命令与结果：
待决假设、已知限制和恢复方式：
```

AI 在范围内连续完成实现、自测和修复。需求、关键设计、业务验收、合并及发布由用户决定。涉及外部仓库创建、上传、收费调用或部署时，根据已经获得的授权执行，并说明相应环境和费用。

## 统一检查入口

使用项目解释器运行：

```powershell
conda run --no-capture-output -n ticket-v1 python scripts/checks.py --suite core
conda run --no-capture-output -n ticket-v1 python scripts/checks.py --suite acceptance
```

- `core` 执行依赖检查、Python 编译、`static` 中 JavaScript 语法检查和 pytest 回归。
- `acceptance` 执行已有 Windows 启动/升级/重启验收和 Edge 浏览器验收，模型采用明确标注的替身。
- `all` 顺序执行以上两组。
- 当前验收环境为 Windows、Python 3.13.5。JavaScript 语法检查需要 PATH 中存在 Node.js；浏览器验收需要 Microsoft Edge。
- 检查入口使用当前 Python 解释器，给子进程隔离模型凭据和日常数据库配置。验收仍使用已有脚本生成的独立数据。
- 结果保存到忽略目录 `outputs/engineering/ENG-001/`；报告记录实际命令、退出码、耗时与未执行检查。
- 真实模型验收通过独立、受控流程运行，记录模型、提示词、数据集及结果。替身结果与真实模型结果各自注明。

## 独立评审

向评审者提供任务要求、代码差异、设计及测试结果，让其重新检查：

- 业务规则和验收条件是否对应。
- 后端身份、权限及归属检查是否有效。
- 事务、唯一约束、版本和幂等是否覆盖相关失败路径。
- 原有调用方与存量数据的兼容性。
- 测试是否核对实际响应和数据结果。
- 配置、启动、迁移、日志和恢复说明是否与实现一致。

记录问题、修改和复测结果。实现者自检与独立评审分别标注。当前单人模式采用自动检查、独立审查记录和用户最终验收；需要其他人员审批的规则在人员及权限就绪后配置。

## GitHub 托管与 CI

仓库托管后使用 `.github/ISSUE_TEMPLATE` 和 PR 模板。`Checks` 工作流针对 `main`、`develop/v1.1` 的 PR，以及配置的分支推送运行。

首次远程运行成功后，核对实际检查名称，再按仓库套餐和权限配置受保护分支。当前 `develop/v1.1` 已要求通过 PR 合入、保持分支最新，并通过 GitHub Actions 提供的 `core-windows`、`acceptance-windows`。管理员也执行规则，禁止强制推送和删除分支。

当前单人模式的额外人员审批数为 0，独立 AI 审查记录和用户最终验收分别保留。扩充人员后再配置实际审批者规则。

远程为用户授权公开发布的 [ticket-agent](https://github.com/gejsvshbdjsbs-sys/ticket-agent)，当前任务见 [草稿 PR #1](https://github.com/gejsvshbdjsbs-sys/ticket-agent/pull/1)。具体 CI 提交、运行与验收状态见 [ENG-001](docs/tasks/ENG-001.md)。敏感配置、日常数据库、备份和验收数据按 `.gitignore` 管理，上传前核对被跟踪文件。

远程 `main` 保留初始化 README；当前源码位于 `develop/v1.1` 和任务分支。默认分支发布、初始历史合入及模板页面自动加载需在后续发布任务中核对。

## 完成与发布

任务完成依据包括验收结果、相关检查、独立评审问题处理、受影响文档以及可追溯提交。外部依赖未就绪时，记录具体未完成项目与下一步。

发布使用确定的候选提交，在独立环境验证关键业务、数据迁移、恢复和备份。发布说明记录依赖、配置、迁移、已知限制及回退方案。代码回退须核对数据库兼容性。

## 参考

- [Google 小变更实践](https://google.github.io/eng-practices/review/developer/small-cls.html)
- [Google 代码评审标准](https://google.github.io/eng-practices/review/reviewer/standard.html)
- [GitHub 分支保护](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)
