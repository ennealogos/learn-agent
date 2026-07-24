# 15 — 提示词组装 (`prompts.py`)

## 概述

`prompts.py` 负责**动态构建和缓存** Agent 的系统提示词（System Prompt）。提示词根据当前上下文状态（可用工具、工作目录、记忆、MCP 服务器）动态变化。

## 核心设计

### 系统提示词的分段结构

```python
PROMPT_SECTIONS = {
    "identity": "You are a coding agent, Act, don't explain.",
    "workspace": f"Working directory: {WORKDIR}",
    "memory": "Relevant memories are injected below when available.",
}
```

**为什么分段？**
- 不同场景需要不同的信息组合
- `identity` 和 `workspace` 始终需要
- `memory` 和 `mcp_servers` 按需注入

### 动态组装

```python
def assemble_system_prompt(context: dict) -> str:
    sections = [
        PROMPT_SECTIONS["identity"],
        PROMPT_SECTIONS["workspace"],
    ]
    
    memories = context.get("memories", "")
    if memories:
        sections.append(f"Relevant memories:\n{memories}")
    
    if context.get("mcp_servers"):
        sections.append(f"Connected MCP servers: {','.join(context['mcp_servers'])}")
    
    return "\n\n".join(sections)
```

**组装逻辑**：
- 始终包含：身份定位 + 工作目录
- 条件包含：记忆（有相关记忆时）+ MCP 服务器列表（有连接时）

### 提示词缓存

```python
_last_context_key = None
_last_prompt = None

def get_system_prompt(context: dict) -> str:
    global _last_context_key, _last_prompt
    
    # 上下文状态的 JSON 序列化作为缓存键
    key = json.dumps(context, sort_keys=True, ensure_ascii=False, default=str)
    
    if key == _last_context_key and _last_prompt:
        safe_print("[cache hit] system prompt unchanged!")
        return _last_prompt
    
    _last_context_key = key
    _last_prompt = assemble_system_prompt(context)
    
    safe_print(f"[assembled] sections: {','.join(loaded)}")
    return _last_prompt
```

**缓存策略**：
- 将整个 `context` 字典 JSON 序列化为字符串作为缓存键
- `sort_keys=True` 保证键顺序不影响结果
- `default=str` 处理不可序列化的对象（如 Path）

**为什么需要缓存？**
- 提示词组装涉及字符串拼接和多条件判断
- 大多数时候上下文状态不变（同一轮对话内）
- 缓存命中时连日志都简化输出

### 上下文状态更新

```python
def update_context(context: dict, messages: list, tool_handler_keys: list) -> dict:
    from .mcp import mcp_clients
    mcp_servers = list(mcp_clients.keys())
    
    memories = ""
    if MEMORY_INDEX.exists():
        content = MEMORY_INDEX.read_text().strip()
        if content:
            memories = content
    
    return {
        "enabled_tools": tool_handler_keys,
        "workspace": str(WORKDIR),
        "memories": memories,
        "mcp_servers": mcp_servers
    }
```

**上下文内容**：
- `enabled_tools`：当前可用的工具列表（影响 LLM 的行为范围）
- `workspace`：当前工作目录
- `memories`：记忆索引内容（非全部记忆，只是索引摘要）
- `mcp_servers`：已连接的 MCP 服务器列表

## System Prompt 的实际效果

组装后的 System Prompt 示例：

```
You are a coding agent, Act, don't explain.

Working directory: /home/user/project

Relevant memories:
- [Python版本要求](python-version.md) - 项目需要 Python 3.11+
- [数据库配置](db-config.md) - 使用 PostgreSQL 15

Connected MCP servers: docs,deploy
```

**设计意图**：
- `Act, don't explain.` → 鼓励 Agent 直接行动，少说废话
- 工作目录 → Agent 知道自己在哪
- 记忆 → 提供历史上下文
- MCP 服务器 → Agent 知道有哪些外部工具可用

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `config.py` | 使用 `WORKDIR`、`MEMORY_INDEX` 等路径常量 |
| `memory.py` | 记忆内容通过 `context["memories"]` 注入提示词 |
| `mcp.py` | MCP 服务器列表通过 `context["mcp_servers"]` 注入 |
| `agent_loop.py` | 每轮调用 `get_system_prompt()` 和 `update_context()` |

## 设计要点

1. **Identity First**：Agent 的身份定位简短有力（"Act, don't explain"）
2. **条件注入**：只在有相关记忆/MCP 时才添加对应段落
3. **缓存优化**：避免重复序列化和组装
4. **状态驱动**：提示词内容完全由 `context` 字典驱动
5. **延迟导入**：MCP 的导入在 `update_context` 内部，避免循环依赖
