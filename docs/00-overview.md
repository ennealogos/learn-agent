# AIAgent 架构总览

## 项目定位

基于 LLM（DeepSeek V4 Pro）的多模态 AI 编码助手，从零构建的 Agent 系统。支持工具调用、任务管理、团队协作、外部工具接入和工作隔离。

## 架构图

```
┌─────────────────────────────────────────────────────────────┐
│                        main.py (CLI 入口)                     │
│  input_reader (用户输入线程) + inbox_poller (收件箱轮询线程)    │
│  queue_processor_loop (Cron 调度守护线程)                      │
└──────────────────────────┬──────────────────────────────────┘
                           │
              ┌────────────▼────────────┐
              │    agent_loop.py         │
              │  ┌─ spawn_subagent    ─┐│
              │  │ (子代理，干净上下文) ││
              │  └────────────────────┘│
              │                        │
              │  主循环 (while True):    │
              │  ┌─── 四级压缩 ──────┐  │
              │  │ L1→L2→L3→L4       │  │
              │  ├─── Cron 注入 ─────┤  │
              │  ├─── LLM 调用 ──────┤  │
              │  ├─── 工具执行 ──────┤  │
              │  ├─── Hook 触发 ─────┤  │
              │  └─── 记忆提取 ──────┘  │
              └────────────┬────────────┘
                           │
    ┌──────────────────────┼──────────────────────┐
    │                      │                      │
    ▼                      ▼                      ▼
┌─────────┐    ┌──────────────────┐    ┌──────────────┐
│  tools   │    │   teammates      │    │   worktree    │
│ bash     │    │  spawn/shutdown  │    │  create/keep  │
│ read/write│   │  plan/review     │    │  /remove      │
│ edit     │    │  claim/complete  │    │               │
│ glob     │    │  send_message    │    └──────────────┘
│ todo     │    └──────────────────┘
│ mcp      │
└─────────┘
```

## 分层架构

| 层级 | 模块 | 职责 |
|------|------|------|
| **入口层** | `main.py` | CLI 界面、多线程事件驱动 |
| **调度层** | `agent_loop.py` | 主循环、子代理、上下文管理 |
| **工具层** | `tool_definitions.py`, `tool_handlers.py` | 工具定义与执行 |
| **安全层** | `hooks.py` | 权限检查、拒绝列表、审批流程 |
| **任务层** | `tasks.py` | 任务 CRUD、依赖图、状态机 |
| **记忆层** | `memory.py` | 记忆存储、YAML 元数据、LLM 检索 |
| **调度层** | `cron.py`, `background.py` | Cron 定时调度、后台异步任务 |
| **协作层** | `teammates.py`, `protocol.py`, `mailbox.py` | 多 Agent 团队、协议握手、消息总线 |
| **隔离层** | `worktree.py` | Git Worktree 任务隔离 |
| **扩展层** | `mcp.py`, `skills.py` | MCP 外部工具、Skill 技能包 |
| **基础设施** | `config.py`, `prompts.py`, `compression.py`, `recovery.py`, `terminal.py` | 配置、提示词、压缩、恢复、终端 |

## 核心数据流

```
用户输入 → input_reader → events Queue
                              │
                              ▼
                  main.py 事件循环 (kind, payload)
                              │
                    ┌─────────▼─────────┐
                    │ run_agent_turn    │
                    │   _locked()       │
                    │                   │
                    │ 1. load_memories  │ ← memory.py
                    │ 2. assemble_tool  │ ← mcp.py
                    │    _pool()        │
                    │ 3. get_system     │ ← prompts.py
                    │    _prompt()      │
                    │ 4. agent_loop()   │
                    │    ├─ 四级压缩    │ ← compression.py
                    │    ├─ cron 注入   │ ← cron.py
                    │    ├─ LLM 调用    │ → DeepSeek API
                    │    ├─ 工具执行    │ ← tool_handlers.py
                    │    ├─ Hook 触发   │ ← hooks.py
                    │    └─ 后台收集    │ ← background.py
                    │ 5. extract_       │ ← memory.py
                    │    memories()     │
                    │ 6. consolidate    │ ← memory.py
                    │    _memories()    │
                    └───────────────────┘
```

## 关键设计模式

### 1. 线程锁保护 (`agent_lock`)
所有 Agent 主循环操作都必须在持有 `agent_lock` 下执行，确保同一时刻只有一个 Agent Loop 在运行。

### 2. 事件驱动架构
- `input_reader` 线程：收集用户输入 → 放入 `events Queue`
- `inbox_poller` 线程：每秒检查队友消息和后台任务 → 放入 `events Queue`
- `queue_processor_loop` 线程：检查 Cron 队列 → 获取锁 → 执行 Agent Loop
- 主线程：消费 `events Queue`，根据事件类型分发

### 3. 循环导入解决
通过模块加载后的"热注入"解决循环依赖：
```python
# agent_loop.py 底部
TOOLHANDLERS["task"] = spawn_subagent
TOOLHANDLERS["spawn_teammate"] = run_spawn_teammate
# ... 其他跨模块工具
```

### 4. 防御性编程
- 大模型幻觉调用不存在的工具 → 捕获返回错误消息
- 工具调用边界成对保护 → 压缩时保证 `tool_call` + `tool_result` 成对
- 用户输入空/退出 → 安全检查
- 路径逃逸检测 → 路径解析后检查是否在工作目录内

## 模块依赖关系

```mermaid
graph TD
    main.py --> agent_loop.py
    main.py --> config.py
    agent_loop.py --> compression.py
    agent_loop.py --> recovery.py
    agent_loop.py --> prompts.py
    agent_loop.py --> memory.py
    agent_loop.py --> cron.py
    agent_loop.py --> hooks.py
    agent_loop.py --> background.py
    agent_loop.py --> tool_definitions.py
    agent_loop.py --> tool_handlers.py
    agent_loop.py --> teammates.py
    agent_loop.py --> protocol.py
    agent_loop.py --> worktree.py
    agent_loop.py --> mcp.py
    agent_loop.py --> terminal.py
    teammates.py --> mailbox.py
    teammates.py --> protocol.py
    teammates.py --> tasks.py
    protocol.py --> mailbox.py
    tool_handlers.py --> tasks.py
    tool_handlers.py --> cron.py
    tool_handlers.py --> compression.py
    tool_handlers.py --> skills.py
    memory.py --> config.py
    skills.py --> config.py
    skills.py --> memory.py
```

## 快速导航

| 文档 | 模块 | 核心功能 |
|------|------|---------|
| [01-config](01-config.md) | `config.py` | 配置、API 客户端、路径常量 |
| [02-agent-loop](02-agent-loop.md) | `agent_loop.py` | 主循环、子代理、工具分发 |
| [03-compression](03-compression.md) | `compression.py` | 四级上下文压缩管线 |
| [04-tasks](04-tasks.md) | `tasks.py` | 任务 CRUD、依赖图、状态机 |
| [05-memory](05-memory.md) | `memory.py` | 记忆系统、YAML 元数据、LLM 检索 |
| [06-cron](06-cron.md) | `cron.py` | Cron 定时调度、表达式解析 |
| [07-hooks](07-hooks.md) | `hooks.py` | Hook 系统、权限检查、审批 |
| [08-background](08-background.md) | `background.py` | 后台异步任务执行 |
| [09-protocol](09-protocol.md) | `protocol.py` | Agent 间通信协议 |
| [10-mailbox](10-mailbox.md) | `mailbox.py` | 基于文件的消息总线 |
| [11-teammates](11-teammates.md) | `teammates.py` | 团队协作、自主认领 |
| [12-worktree](12-worktree.md) | `worktree.py` | Git Worktree 隔离 |
| [13-mcp](13-mcp.md) | `mcp.py` | MCP 外部工具接入 |
| [14-skills](14-skills.md) | `skills.py` | Skill 技能系统 |
| [15-prompts](15-prompts.md) | `prompts.py` | 系统提示词动态组装 |
| [16-recovery](16-recovery.md) | `recovery.py` | 错误恢复与重试 |
| [17-tools](17-tools.md) | `tool_definitions.py` / `tool_handlers.py` | 工具定义与处理函数 |
| [18-terminal](18-terminal.md) | `terminal.py` | 终端安全输出 |
