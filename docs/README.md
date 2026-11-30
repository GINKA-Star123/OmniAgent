# 项目文档导航

当前文档按“配置与运维、质量评测、版本规划、历史学习”划分。日常按任务选择入口，不需要通读所有版本记录；业务行为以当前源码为准，历史代码示例不直接覆盖现有实现。

## 日常入口

| 目标 | 文档 |
| --- | --- |
| 项目启动与能力概览 | [项目 README](../README.md) |
| 环境变量、Provider 与默认值 | [配置参考](config-reference.md) |
| 请求追踪、阶段耗时与错误 | [API 可观测性](api-observability.md) |
| Redis 执行状态与部署门禁 | [执行状态与门禁](operations/v1.2-execution-state-and-gates.md) |
| 仓库治理与检查工具 | [仓库约定](repo-governance.md) |
| 移动端三终端联调（后端 + Cloudflare + 出码） | [三终端启动手册](mobile-3-terminal-startup.md) |
| 开始质量评测 | [评测导航](quality/README.md)，再按[总流程](quality/project-evaluation-workflow.md)执行 |

不为已经删除的旧路线/补丁文档创建空壳转发页。新增操作统一更新对应指南，运行结果归入历史或原始报告；不要把同一状态复制到多个导航页面。密钥、私有环境文件、原始回答与 Judge 调试材料不写入公开文档。
