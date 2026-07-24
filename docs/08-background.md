# 08 — 后台任务管理 (`background.py`)

## 概述

`background.py` 实现了**长期运行命令的异步执行与结果收集**机制。当 Agent 需要执行可能耗时 30 秒以上的命令（如 `npm install`、`docker build`）时，将其放入后台线程执行，避免阻塞 Agent 主循环。

## 设计动机

Agent 主循环是**同步**的：LLM 调用 → 工具执行 → 结果回传 → 下一个 LLM 调用。如果某个工具执行耗时 3 分钟，Agent 将被完全阻塞。

**解决方案**：将慢操作分离到后台线程，Agent 继续处理其他工作，命令完成后通过消息通知 Agent。

## 慢操作检测

### 模型显式标记（优先）
LLM 可以在工具调用参数中设置 `run_in_background: true`：
```json
{
    "name": "bash",
    "arguments": {
        "command": "npm install",
        "run_in_background": true
    }
}
```

### 启发式规则（回退）
当模型没有显式标记时，通过关键词匹配判断：

```python
def is_slow_operation(tool_name: str, tool_input: dict) -> bool:
    if tool_name != "bash":
        return False  # 目前只有 bash 命令支持后台执行
    cmd = tool_input.get("command", "").lower()
    slow_keywords = [
        "install", "build", "test", "deploy", "compile",
        "docker build", "pip install", "npm install",
        "cargo build", "pytest", "make"
    ]
    return any(kw in cmd for kw in slow_keywords)
```

### 双策略决策

```python
def should_run_background(tool_name: str, tool_input: dict) -> bool:
    if tool_input.get("run_in_background"):
        return True                          # 模型明确标记 → 后台
    return is_slow_operation(tool_name, tool_input)  # 否则回退启发式
```

## 后台执行流程

### `start_background_task()`

```python
def start_background_task(tool_call) -> str:
    global _bg_counter
    _bg_counter += 1
    bg_id = f"bg_{_bg_counter:04d}"

    def worker():
        result = execute_tool(tool_call)
        with background_lock:
            background_tasks[bg_id]["status"] = "completed"
            background_results[bg_id] = result

    with background_lock:
        background_tasks[bg_id] = {
            "tool_call_id": tool_call.id,
            "command": cmd,
            "status": "running"
        }

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return bg_id
```

**关键设计**：
- **daemon 线程**：主线程退出时自动终止，不阻止进程退出
- **bg_id 占位**：返回 `bg_{序号}` 作为工具调用的占位结果，LLM 看到这个 ID 知道任务已被分派
- **线程安全**：`background_lock` 保护共享状态的读写

### 结果收集

```python
def collect_background_results() -> list[str]:
    with background_lock:
        ready_ids = [bid for bid, t in background_tasks.items()
                     if t["status"] == "completed"]

    notifications = []
    for bg_id in ready_ids:
        with background_lock:
            task = background_tasks.pop(bg_id)
            output = background_results.pop(bg_id, "")
        notifications.append(
            f"<task_notification>\n"
            f"  <task_id>{bg_id}</task_id>\n"
            f"  <status>completed</status>\n"
            f"  <command>{task['command']}</command>\n"
            f"  <summary>{output[:200]}</summary>\n"
            f"</task_notification>"
        )
    return notifications
```

**结构化通知**：使用 XML 标签格式封装结果，让 LLM 可以结构化地解析后台任务完成通知。

### 轮询唤醒

```python
def has_pending_background() -> bool:
    """非破坏性检查：是否有已完成的后台任务等待收集。"""
    with background_lock:
        return any(t["status"] == "completed" for t in background_tasks.values())
```

在 `main.py` 的 `inbox_poller` 中每秒调用一次：
```python
def inbox_poller():
    while True:
        time.sleep(1)
        if BUS.peek("lead"):
            events.put(("wake", "inbox"))
        elif has_pending_background():
            events.put(("wake", "background"))
```

当有已完成的后台任务时，向事件队列放入 `("wake", "background")`，唤醒主循环处理。

## 数据流

```
Agent Loop
   │
   ├─ should_run_background() == True
   │     │
   │     ├─ start_background_task(tool_call)
   │     │     └─ 返回 bg_id → 作为工具结果注入 LLM 对话
   │     │
   │     └─ daemon thread
   │           └─ execute_tool(tool_call)
   │                 └─ 完成 → background_results[bg_id] = result
   │
   ├─ inbox_poller (1s 间隔)
   │     └─ has_pending_background() == True
   │           └─ events.put(("wake", "background"))
   │
   └─ 下一轮 agent_loop
         └─ collect_background_results()
               └─ 注入 task_notification 到对话
```

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `agent_loop.py` | 判断是否后台执行 + 收集结果 |
| `tool_handlers.py` | 后台线程中调用 `execute_tool()` |
| `main.py` | `inbox_poller` 轮询 `has_pending_background()` |

## 设计要点

1. **非阻塞**：Agent 不会因慢命令而停顿
2. **双策略检测**：模型显式标记 + 关键词启发式，覆盖更多场景
3. **结构化通知**：XML 格式让 LLM 高效解析完成通知
4. **daemon 线程**：进程退出时自动清理，无僵尸线程风险
5. **仅限 bash**：目前只对 bash 命令做后台检测（文件读写通常很快）
