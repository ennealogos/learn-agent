# 07 — Hook 系统与权限检查 (`hooks.py`)

## 概述

`hooks.py` 实现了 Agent 的**安全护栏**和**可观测性**基础设施。通过 Hook 事件管道，在关键生命周期节点插入检查和日志逻辑。

## Hook 生命周期

```
UserPromptSubmit → [用户输入验证, 上下文注入]
       │
       ▼
   LLM 调用
       │
       ▼
   PreToolUse → [权限检查, 执行日志]
       │
       ▼
   工具执行
       │
       ▼
   PostToolUse → [大输出告警, 副作用处理]
       │
       ▼
   Stop → [会话统计]
```

## Hook 注册与触发

```python
HOOKS = {
    "UserPromptSubmit": [],
    "PreToolUse": [],
    "PostToolUse": [],
    "Stop": []
}

def register_hook(event: str, callback):
    HOOKS[event].append(callback)

def trigger_hooks(event: str, *args):
    for callback in HOOKS[event]:
        output = callback(*args)
        if output is not None:  # 第一个非 None 返回值阻断管道
            return output
    return None
```

**关键设计**：
- **管道短路**：任一 Hook 返回非 None 值时，后续 Hook 不再执行。这用于权限检查——第一个拒绝即阻断。
- **参数透传**：`*args` 允许不同事件传递不同的参数

## 三道安全闸门

### 第一道：硬拒绝列表 (`check_deny_list`)

```python
DENY_LIST = [
    "rm -rf /", "sudo", "shutdown", "reboot",
    "mkfs", "dd if=", "> /dev/sda",
]

def check_deny_list(command: str) -> str | None:
    for pattern in DENY_LIST:
        if pattern in command:
            return f"Blocked: \"{pattern}\" is on the deny list."
    return None
```

**绝对不可执行**的命令。不需要用户确认，直接拒绝。

### 第二道：规则匹配 (`check_rules`)

```python
PERMISSION_RULES = [
    {
        "tools": ["write_file", "edit_file"],
        "check": lambda args: not (WORKDIR / args.get("path", "")).resolve().is_relative_to(WORKDIR),
        "message": "Writing outside workspace."
    },
    {
        "tools": ["bash"],
        "check": lambda args: any(kw in args.get("command", "")
                                  for kw in ["rm ", "> /etc/", "chmod 777"]),
        "message": "Potentially destructive command."
    }
]
```

**基于规则的危险操作检测**：
- 工作目录外写文件：通过 `Path.resolve().is_relative_to()` 检测路径逃逸
- 危险命令：匹配特定关键词

### 第三道：用户审批 (`ask_user`)

```python
def ask_user(tool_name: str, args: dict, reason: str) -> str:
    print(f"\n ⚠️ {reason}")
    print(f"    Tool: {tool_name}({args})")
    choice = input("    Allow? (Y/N) ").strip().lower()
    return "allow" if choice in ("y", "yes") else "deny"
```

**人机协作**：当规则匹配到潜在危险操作时，暂停等待用户确认。

### 三道闸门的组合 (`permission_hook`)

```python
def permission_hook(tool_call) -> str | None:
    args = json.loads(tool_call.function.arguments)
    
    # 第一道：硬拒绝
    if tool_call.function.name == "bash":
        reason = check_deny_list(args.get("command", ""))
        if reason:
            return reason

    # 第二道 + 第三道：规则匹配 → 用户审批
    reason = check_rules(tool_call.function.name, args)
    if reason:
        decision = ask_user(tool_call.function.name, args, reason)
        if decision == "deny":
            return "Permission denied by user."

    return None  # 允许通过
```

---

## 默认 Hook 回调

### `context_inject_hook` (UserPromptSubmit)
```python
def context_inject_hook(query: str) -> str | None:
    safe_print(f"[HOOK] UserPromptSubmit: working in {WORKDIR}")
    return None  # 返回 None = 不阻断
```
日志记录当前工作目录。

### `log_hook` (PreToolUse)
```python
def log_hook(tool_call):
    # 根据工具类型，打印不同的格式化日志
    if name == "bash":
        safe_print(f"> bash$ {args.get('command')}")
    elif name == "read_file":
        safe_print(f"> read_file: {args.get('path')}")
    # ...
```
**可观测性**：每个工具调用都有清晰的日志输出。

### `large_output_hook` (PostToolUse)
```python
def large_output_hook(tool_call, output):
    if len(str(output)) > 100000:
        safe_print(f"[HOOK] ⚠️ Large output from {tool_call.function.name}.")
```
**异常检测**：超过 100KB 的输出发出警告。

### `summary_hook` (Stop)
```python
def summary_hook(messages: list) -> str | None:
    tool_count = sum(1 for m in messages if isinstance(m, dict) and m.get("role") == "tool")
    safe_print(f"[HOOK] Stop: session used {tool_count} tool calls")
    return None
```
**会话统计**：报告会话中使用的工具调用次数。

---

## 默认注册

```python
register_hook("UserPromptSubmit", context_inject_hook)
register_hook("PreToolUse", permission_hook)  # 权限检查必须在日志之前
register_hook("PreToolUse", log_hook)
register_hook("PostToolUse", large_output_hook)
register_hook("Stop", summary_hook)
```

**注册顺序很重要**：`permission_hook` 在 `log_hook` 之前注册，这样被拒绝的操作不会产生误导性的"执行中"日志。

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `agent_loop.py` | 主循环和子代理都在工具执行前后触发 Hook |
| `config.py` | 使用 `WORKDIR` 做路径逃逸检测 |
| `terminal.py` | 使用 `safe_print` 输出日志 |

## 设计要点

1. **三道防线**：硬拒绝（不可绕过） → 规则匹配（可配置） → 用户审批（人机协作）
2. **管道短路**：返回非 None 即阻断，避免后续 Hook 的副作用
3. **可扩展**：`register_hook` 允许用户注册自定义 Hook
4. **路径安全**：`Path.is_relative_to()` 是防止路径逃逸的核心方法
5. **日志优先于执行**：PreToolUse 日志在工具真正执行之前打印（失败时有助于调试）
