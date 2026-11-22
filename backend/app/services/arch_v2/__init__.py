"""Architecture v2 服务层。

对应《AI 商业网文共创平台：核心架构与完整工作流设计方案》的落地实现。每个
子模块只负责一个权威对象，写路径尽量复用既有服务（`state.service.commit_delta`
是唯一事实提交入口）。

模块边界：

- `authority`     权威归属、冲突矩阵、严重度单调
- `documents`     Story Bible 一级文档（版本化）
- `context`       Context Assembler（预算化装配）
- `contract_constitution` 两段契约编译 + 判定器绑定
- `spec`          Chapter Spec 三段编译
- `delta`         Delta Draft 提取 / 编辑 / 批准 / 提交
- `validation`    确定性校验 + 模型建议 + validation_runs
- `canon`         Canon Events 语义层
- `foreshadow_manager` 伏笔状态机与证据链
- `narrative`     叙事信号（派生，永不阻断）
- `provenance`    依赖边与过期传播
- `unknown`       未决信息派生索引
- `pipeline`      Spec → Draft → Render → Commit 编排
- `onboarding`    开书四步确认
"""
