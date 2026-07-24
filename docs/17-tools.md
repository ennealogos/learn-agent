# 17 — 工具定义与处理函数 (`tool_definitions.py` / `tool_handlers.py`)

## 概述

这两个模块实现了 Agent 的**工具系统**——工具能力向 LLM 的声明（JSON Schema）和工具的实际执行逻辑。

- `tool_definitions.py`：工具的 JSON Schema 定义（告诉 LLM "我能做什么"）
- `tool_handlers.py`：工具的实际执行函数（真正去做）

## 工具架构

```
tool_definitions.py          tool_handlers.py
┌──────────────────┐       ┌──────────────────────┐
│ BASE_TOOLS        │       │ BASE_TOOLHANDLERS     │
│ ├─ bash           │───┬──│ ├─ run_bash           │
│ ├─ read_file      │   │  │ ├─ run_read           │
│ ├─ write_file     │   │  │ ├─ run_write          │
│ ├─ edit_file      │   │  │ ├─ run_edit           │
│ ├─ glob           │   │  │ ├─ run_glob           │
│ ├─ todo_write     │   │  │ ├─ run_todo_write     │
│ ├─ load_skill     │   │  │ ├─ load_skill         │
│ ├─ compact        │   │  │ ├─ compact_history    │
│ ├─ schedule_cron  │   │  │ ├─ run_schedule_cron  │
│ ├─ list_crons     │   │  │ ├─ run_list_crons     │
│ └─ cancel_cron    │   │  │ └─ run_cancel_cron    │
└──────────────────┘   │  └──────────────────────┘
                       │
┌──────────────────┐   │  ┌──────────────────────┐
│ TOOLS (额外)      │   │  │ TOOLHANDLERS (额外)   │
│ ├─ task           │   │  │ ├─ spawn_subagent    │
│ ├─ create_task    │   ├──│ ├─ run_create_task   │
│ ├─ list_tasks     │   │  │ ├─ run_list_tasks    │
│ ├─ get_task       │   │  │ ├─ run_get_task      │
│ ├─ claim_task     │   │  │ ├─ run_claim_task    │
│ └─ complete_task  │   │  │ └─ run_complete_task │
└──────────────────┘   │  └──────────────────────┘
                       │
┌──────────────────┐   │
│ 子代理工具         │   │  ┌──────────────────────┐
│ SUB_TOOLS         │   └──│ SUB_TOOLHANDLERS      │
│ (TOOLS 的子集)     │      │ (BASE 的子集)         │
│ 不含 task/cron    │      │ 不含 task/cron        │
└──────────────────┘      └──────────────────────┘
```

## 工具定义 (JSON Schema)

每个工具遵循 OpenAI Function Calling 格式：

```json
{
    "type": "function",
    "function": {
        "name": "bash",
        "description": "Run a shell command.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The shell command to execute."
                },
                "run_in_background": {
                    "type": "boolean",
                    "description": "Set to true for slow commands..."
                }
            },
            "required": ["command"]
        }
    }
}
```

**关键原则**：
- `description` 要清晰，LLM 依赖它决定何时使用工具
- `required` 字段准确，缺失必填参数会导致 LLM 调用失败
- 参数描述中的提示会影响 LLM 的行为（如 `run_in_background` 的描述解释了使用场景）

## 工具处理函数

### bash 执行

```python
def run_bash(command: str, cwd: Path = None, **kwargs) -> str:
    dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]
    if any(d in command for d in dangerous):
        return "ERROR: dangerous command blocked!"

    result = subprocess.run(
        command, shell=True, cwd=cwd or WORKDIR,
        capture_output=True, text=True, timeout=120
    )
    out = (result.stdout + result.stderr).strip()
    return out[:50000] if out else "(no output)"
```

**安全措施**：
- 硬编码危险命令黑名单（第一道防线，Hook 系统的 `check_deny_list` 是第二道）
- 120 秒超时
- 输出截断至 50,000 字符

### 文件读写

```python
def safe_path(p: str, cwd: Path = None) -> Path:
    """安全路径解析：确保目标路径在工作目录内。"""
    base = cwd or WORKDIR
    path = (base / p).resolve()
    try:
        path.relative_to(base)  # 路径逃逸检测
    except ValueError:
        raise ValueError(f"Path escape workspace: {p}")
    return path
```

`safe_path` 是文件操作的安全核心——所有路径操作必须经过此函数验证。

```python
def run_read(path: str, offset: int = 0, limit: int | None = None, cwd: Path = None) -> str:
    lines = safe_path(path, cwd).read_text().splitlines()
    total_lines = len(lines)
    if offset: lines = lines[offset:]
    if limit and limit < len(lines):
        lines = lines[:limit]
        remaining = total_lines - (offset + limit)
        if remaining > 0:
            lines.append(f"... ({remaining} more lines)")
    return "\n".join(lines)
```

**智能截断**：读取大文件时，显示剩余行数提示。

### glob 搜索

```python
def run_glob(pattern: str) -> str:
    result = []
    for match in _glob.glob(pattern, root_dir=WORKDIR):
        if (WORKDIR / match).resolve().is_relative_to(WORKDIR):
            result.append(match)
    return "\n".join(result) if result else "(no matches)"
```

**双重隔离**：`root_dir=WORKDIR` 限制搜索范围，`is_relative_to` 防止符号链接逃逸。

### todo 管理

```python
def run_todo_write(todos: list) -> str:
    global CURRENT_TODOS
    CURRENT_TODOS = todos
    # 格式化输出
    for t in CURRENT_TODOS:
        icon = {"pending": "⏸️", "in_progress": "➡️", "completed": "✅"}[t["status"]]
        lines.append(f" [{icon}]{t['content']}")
    return f"Updated {len(CURRENT_TODOS)} tasks."
```

## 工具分发

```python
def execute_tool(tool_call, toolhandlers=None) -> str:
    name = tool_call.function.name
    args = json.loads(tool_call.function.arguments)
    handlers = toolhandlers if toolhandlers is not None else TOOLHANDLERS
    handler = handlers.get(name)
    if handler:
        return handler(**args)
    return f"Unknown tool: {name}"
```

**参数解包**：`handler(**args)` 将 JSON 参数字典解包为 Python 关键字参数。

## 工具映射表

三个层级的映射表：

| 映射表 | 用途 | 使用者 |
|--------|------|--------|
| `BASE_TOOLHANDLERS` | 基础执行工具 | 所有 Agent |
| `TOOLHANDLERS` | 完整工具集（BASE + 任务 + 子代理占位） | Lead Agent |
| `SUB_TOOLHANDLERS` | 子代理工具（BASE 子集，仅 `WORKER_TOOLS_NAMES`） | 子代理 |

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `tasks.py` | 任务工具的处理函数（`run_create_task` 等） |
| `cron.py` | Cron 工具的处理函数（`run_schedule_cron` 等） |
| `compression.py` | `compact_history` 作为 `compact` 工具的处理函数 |
| `skills.py` | `load_skill` 工具的处理函数 |
| `background.py` | 后台任务中调用 `execute_tool` |

## 设计要点

1. **声明与实现分离**：Schema 和 Handler 分属两个模块，各司其职
2. **多层工具集**：Lead、子代理、队友各有不同的工具权限
3. **路径安全**：`safe_path` 是所有文件操作的唯一入口
4. **超时与截断**：所有外部操作都有超时和输出大小限制
5. **防御性出错处理**：未知工具、执行异常都有友好的错误返回
