# 11 — 团队协作系统 (`teammates.py`)

## 概述

`teammates.py` 实现了 AIAgent 的**多 Agent 团队协作**系统，支持：
- 队友创建与生命周期管理
- 队友间消息通信
- 计划提交与审批
- 任务自主认领（IDLE 时扫描任务板）

## 队友线程模型

每个队友在一个**独立的后台线程**中运行，拥有：
- 自己的 LLM 对话上下文
- 自己的工具集（`TEAMMATE_TOOLS`）
- 自己的收件箱（通过 `MessageBus`）
- 自己的 Worktree 工作目录（可选）

```
┌─────────────────────────────────────────────┐
│                 Lead (主线程)                 │
│  agent_loop() ←→ TOOLHANDLERS              │
│         │                                    │
│         ├─ spawn_teammate("alice", ...)      │
│         ├─ send_message("alice", ...)        │
│         ├─ request_shutdown("alice")         │
│         └─ review_plan("req_123", ...)      │
└─────────────┬───────────────────────────────┘
              │
    ┌─────────┼─────────┬─────────┐
    ▼         ▼         ▼         ▼
┌───────┐ ┌───────┐ ┌───────┐ ┌───────┐
│ alice │ │  bob  │ │ carol │ │  ...  │
│Thread │ │Thread │ │Thread │ │Thread │
└───────┘ └───────┘ └───────┘ └───────┘
```

## 队友工具集

队友比子代理拥有更多工具：

```python
TEAMMATE_TOOLS = SUB_TOOLS + [
    send_message,   # 向其他 Agent 发送消息
    submit_plan,    # 向 Lead 提交计划请求审批
    list_tasks,     # 查看任务板（为自主认领做准备）
    get_task,       # 获取任务详情
    claim_task,     # 认领任务
    complete_task,  # 完成任务
]
```

**与子代理的关键区别**：队友可以管理任务和与其他 Agent 通信，而子代理只能执行基础文件/I/O 操作。

## 队友创建流程

```python
def spawn_teammate_thread(name: str, role: str, prompt: str) -> str:
    if name in active_teammates:
        return f"Teammate '{name}' already exists."
    
    system = (f"You are '{name}', a {role}. "
              f"Use tools to complete tasks. "
              f"Send results via send_message to 'lead'.")
    
    # 创建线程并启动队友循环
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    active_teammates[name] = True
```

**队友的 System Prompt** 专门指示它：
1. 使用工具完成任务
2. 通过 `send_message` 向 Lead 报告结果
3. 明确角色定位（如 "backend developer"）

## 队友主循环

```python
def run():
    wt_ctx = {"path": None}  # Worktree 上下文
    
    while True:
        # 1. 检查收件箱（Lead 的消息）
        inbox_msgs = BUS.read_inbox(name)
        for msg in inbox_msgs:
            should_stop = handle_inbox_message(name, msg, messages)
            if should_stop:
                return  # 收到关闭请求，优雅退出
        
        # 2. 如果没有待处理消息且任务板有待认领任务，自主认领
        if not messages or messages[-1]["role"] == "assistant":
            unclaimed = scan_unclaimed_tasks()
            if unclaimed:
                # 自动认领第一个可执行任务
                claim_task(unclaimed[0]["id"], owner=name)
        
        # 3. LLM 调用 + 工具执行（最多 10 轮）
        for _ in range(10):
            response = client.chat.completions.create(
                model=PRIMARY_MODEL,
                tools=TEAMMATE_TOOLS,
                messages=messages
            )
            # ... 工具调用处理
            if response.choices[0].finish_reason != "tool_calls":
                break
        
        # 4. 空闲等待
        time.sleep(IDLE_POLL_INTERVAL)
```

**关键设计**：
- 最多 10 轮工具调用（防止队友陷入无限循环）
- IDLE 时 5 秒轮询一次收件箱和任务板
- 接收到 `shutdown_request` 后立即停止

## 收件箱消息处理

```python
def handle_inbox_message(name: str, msg: dict, messages: list) -> bool:
    msg_type = msg.get("type", "message")
    meta = msg.get("metadata", {})
    
    # Lead 发来的停止请求 → 批准并退出
    if msg_type == "shutdown_request":
        BUS.send(name, "lead", "Shutting down gracefully.",
                 "shutdown_response",
                 {"request_id": meta["request_id"], "approve": True})
        return True  # 停止队友循环
    
    # Lead 对计划审批的回复 → 注入到对话
    if msg_type == "plan_approve_response":
        if meta.get("approve"):
            messages.append({"role": "user", "content": "[Plan approved] Proceed."})
        else:
            messages.append({"role": "user", "content": f"[Plan rejected] Feedback: {msg['content']}"})
    
    return False  # 继续运行
```

## 自主认领机制

```python
# IDLE 时自动扫描任务板
unclaimed = scan_unclaimed_tasks()  # from tasks.py
if unclaimed:
    task = unclaimed[0]
    claim_task(task["id"], owner=name)
    # 如果任务有绑定的 worktree，设置为当前工作目录
    if task.get("worktree"):
        wt_ctx["path"] = str(WORKTREES_DIR / task["worktree"])
```

**触发条件**：
- 队友当前没有待处理的消息（刚启动或刚完成上一轮工作）
- 任务板上有 `pending` + `依赖满足` + `无 owner` 的任务

## 工作目录管理

队友支持动态切换工作目录：

```python
def _run_claim_task(task_id: str):
    result = claim_task(task_id, owner=name)
    if "Claimed" in result:
        task = load_task(task_id)
        if task.worktree:
            wt_ctx["path"] = str(WORKTREES_DIR / task.worktree)
        else:
            wt_ctx["path"] = None
    return result
```

认领任务时，如果任务绑定了 Worktree，队友自动切换到该 Worktree 目录下工作。

## 工具函数

| 工具 | 函数 | 说明 |
|------|------|------|
| `send_message` | `make_send_message(from_agent)` | 向其他 Agent 发送消息 |
| `submit_plan` | `make_submit_plan(from_agent)` | 向 Lead 提交计划审批 |
| `list_tasks` | `_run_list_tasks()` | 查看任务板 |
| `get_task` | `get_task(task_id)` | 获取任务详情 |
| `claim_task` | `_run_claim_task(task_id)` | 认领任务 + 自动切换 Worktree |
| `complete_task` | `complete_task(task_id)` | 完成任务（触发下游解锁） |

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `mailbox.py` | 所有消息通过 `BUS` 收发 |
| `protocol.py` | 计划审批和关闭请求通过协议系统 |
| `tasks.py` | 扫描任务板、认领/完成任务 |
| `worktree.py` | 认领任务时自动切换 Worktree 目录 |
| `agent_loop.py` | Lead 通过热注入的工具函数管理队友 |

## 设计要点

1. **daemon 线程**：队友线程不阻止进程退出
2. **轮次限制**：最多 10 轮 LLM 调用，防止死循环
3. **自主认领**：队友 IDLE 时主动找活干，无需 Lead 逐个指派
4. **工作目录隔离**：通过 Worktree 机制为每个任务创建独立环境
5. **优雅关闭**：收到 `shutdown_request` 后批准并退出，不会丢失中间结果
6. **角色定位**：通过 System Prompt 赋予队友明确的角色身份
