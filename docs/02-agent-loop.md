# 02 — 主循环与子代理 (`agent_loop.py`)

## 概述

`agent_loop.py` 是 AIAgent 的**核心调度器**，负责：
- **子代理**的创建、运行与清理
- **主循环** (`agent_loop`) 的编排：压缩 → Cron → LLM 调用 → 工具执行 → Hook
- 跨模块工具的热注入（解决循环导入）

## 子代理系统

### 设计动机

当 Agent 需要处理复杂的子任务时，直接在主循环中处理会导致：
- 上下文污染（子任务不相关的工具输出占用上下文窗口）
- 注意力分散（LLM 难以在大量无关信息中聚焦）

**解决方案**：子代理拥有**干净的上下文**，只需一个任务描述就能独立完成工作。

### `spawn_subagent()` 实现

```python
SUB_SYSTEM = (
    f"You are a coding agent at {WORKDIR}. "
    "Complete the task you were given, then return a concise summary. "
    "Do not delegate further."  # 禁止递归分派
)

def spawn_subagent(description: str, **kwargs) -> str:
    messages = [
        {"role": "system", "content": SUB_SYSTEM},
        {"role": "user", "content": description}
    ]
    for _ in range(30):  # 最多 30 轮
        response = client.chat.completions.create(...)
        # ... 工具调用处理
        if response.choices[0].finish_reason != "tool_calls":
            break  # 正常结束或最后一次回复
    return response_msg.content or "Sub-agent finished without final text."
```

**关键设计**：
1. **轮次限制**：最多 30 轮，防止死循环
2. **干净上下文**：只包含 system + 任务描述，不共享主循环历史
3. **禁止分派**：`"Do not delegate further"` 防止子代理无限递归创建
4. **工具子集**：子代理只能使用 `SUB_TOOLS`（bash/read/write/edit/glob/todo/compact），不能创建任务或队友
5. **结果返回**：子代理的最后一条回复就是其工作摘要，直接返回给主循环

### 子代理的 Hook 支持

```python
blocked_reason = trigger_hooks("PreToolUse", tool_call)
if blocked_reason:
    messages.append({"role": "tool", "tool_call_id": tool_call.id, "content": blocked_reason})
    continue
```

子代理也经过完整的 Hook 管道，特别是权限检查，确保子代理不能做危险操作。

## 主循环 (`agent_loop`)

### 核心流程

```
agent_loop(messages, context) → 返回更新后的 context
│
├─ 1. load_memories(messages)           # 注入相关记忆
├─ 2. assemble_tool_pool()              # 组装工具池（基础 + MCP）
├─ 3. get_system_prompt(context)        # 构建系统提示词
│
└─ while True:
    ├─ messages_snapshot = copy(messages)  # 保存快照
    │
    ├─ 四级压缩管线:
    │   ├─ L3: tool_result_budget()     # 大输出落盘
    │   ├─ L1: snip_compact()           # 裁剪中间消息
    │   ├─ L2: micro_compact()          # 旧结果占位
    │   └─ L4: compact_history()        # LLM 摘要（若仍超标）
    │
    ├─ Nag 提醒：3 轮不用 todo_write → 注入提醒
    ├─ Cron 注入：已触发的定时任务 → 注入提示词
    │
    ├─ LLM 调用:
    │   ├─ with_retry(fn, state)        # 带重试的 API 调用
    │   ├─ 记忆注入（本轮对话的最后一条 user 消息）
    │   └─ client.chat.completions.create()
    │
    ├─ 输出截断恢复:
    │   ├─ 检测 finish_reason == "length"
    │   ├─ 升级 max_tokens（DEFAULT → ESCALATED）
    │   └─ 追加 CONTINUATION_PROMPT
    │
    ├─ 工具执行:
    │   ├─ Hook: PreToolUse
    │   ├─ 后台判断: should_run_background()
    │   │   ├─ 是 → start_background_task()
    │   │   └─ 否 → execute_tool()
    │   ├─ Hook: PostToolUse
    │   └─ todo_write 检测: 更新 rounds_since_todo
    │
    ├─ 后台结果收集:
    │   └─ collect_background_results()
    │       └─ 注入 task_notification
    │
    └─ 没有工具调用 → 本轮结束 → break
```

### 工具热注入

由于 Python 的循环导入问题，主循环结束处进行工具热注入：

```python
# 将主线程依赖工具注入 TOOLHANDLERS（解决循环导入）
TOOLHANDLERS["task"] = spawn_subagent
TOOLHANDLERS["spawn_teammate"] = run_spawn_teammate
TOOLHANDLERS["send_message"] = run_send_message
TOOLHANDLERS["check_inbox"] = run_check_inbox
TOOLHANDLERS["request_shutdown"] = run_request_shutdown
TOOLHANDLERS["request_plan"] = run_request_plan
TOOLHANDLERS["review_plan"] = run_review_plan
TOOLHANDLERS["create_worktree"] = run_create_worktree
TOOLHANDLERS["keep_worktree"] = run_keep_worktree
TOOLHANDLERS["remove_worktree"] = run_remove_worktree
TOOLHANDLERS["connect_mcp"] = run_connect_mcp
```

**设计意图**：这些工具函数从其他模块导入（如 `teammates.py`），而那些模块也需要导入 `agent_loop.py` 中的某些符号。通过在模块加载完成后"热注入"，避免了循环导入。

## 会话管理

### `init_session_context()`
初始化全局会话状态：`session_history`（对话历史）和 `session_context`（上下文状态）。

### `run_agent_turn_locked()`
线程安全的 Agent 执行入口：
1. 获取 `agent_lock`
2. 如果 `session_history` 已满（达到 `MAX_HISTORY_TURNS`），触发 LLM 摘要
3. 调用 `agent_loop(session_history, session_context)`
4. 提取新记忆 → 合并记忆
5. 释放锁

### Nag 提醒机制
```python
if rounds_since_todo >= 3 and messages:
    messages.append({
        "role": "user",
        "content": "<reminder>Update your todos.</reminder>"
    })
    rounds_since_todo = 0
```

LLM 有时会"忘记"更新 todo 列表。连续 3 轮没有 `todo_write` 调用时，自动注入提醒消息。

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `compression.py` | 每轮开始时执行四级压缩管线 |
| `memory.py` | 开始时加载记忆，结束时提取+合并记忆 |
| `cron.py` | 每轮注入已触发的定时任务 |
| `hooks.py` | 工具执行前后触发 Hook |
| `background.py` | 判断是否后台执行，收集后台结果 |
| `recovery.py` | API 调用包装在 with_retry 中 |
| `mcp.py` | 动态组装工具池 |
| `prompts.py` | 构建系统提示词 |
| `teammates.py` | 队友相关工具的热注入入口 |
| `protocol.py` | 协议工具的热注入入口 |
| `worktree.py` | Worktree 工具的热注入入口 |

## 设计要点

1. **单一职责的主循环**：只做编排，不直接执行工具逻辑
2. **快照模式**：压缩前保存消息快照，供记忆提取使用（压缩前的完整信息）
3. **深度拷贝**：每次 LLM 调用前拷贝消息列表，防止并发修改
4. **子代理的隔离性**：子代理不能创建任务、不能管理队友，只能执行基础操作
5. **轮次安全**：子代理最多 30 轮，主循环理论上无限（依赖压缩维持上下文）
