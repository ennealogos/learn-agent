# 13 — MCP 外部工具接入 (`mcp.py`)

## 概述

`mcp.py` 实现了 **Model Context Protocol (MCP)** 客户端，允许 Agent 动态发现和调用外部工具。MCP 工具通过 `mcp__{server}__{tool}` 命名空间接入 Agent 的工具池。

## 设计动机

Agent 的内置工具有限（bash、文件读写、glob 等）。真实场景中需要对接各种外部服务：
- 文档搜索 API
- 部署系统
- 数据库查询
- 第三方 SaaS API

**解决方案**：MCP 协议定义了一种标准化的工具发现和调用方式，Server 端暴露工具描述，Client 端自动发现并集成。

## 核心类

### MCPClient

```python
class MCPClient:
    """通过 MCP server 发现并调用工具"""
    def __init__(self, name: str):
        self.name = name
        self.tools: list[dict] = []           # 工具定义列表
        self._handlers: dict[str, callable] = {}  # 工具名 → 处理函数

    def register(self, tool_defs: list[dict], handlers: dict[str, callable]):
        """注册服务器提供的工具定义和处理函数"""
        self.tools = tool_defs
        self._handlers = handlers

    def call_tool(self, tool_name: str, args: dict) -> str:
        """调用已注册的工具"""
        handler = self._handlers.get(tool_name)
        if not handler:
            return f"MCP error: unknown tool '{tool_name}'"
        try:
            return handler(**args)
        except Exception as e:
            return f"MCP error: {e}"
```

### 全局客户端注册表

```python
mcp_clients: dict[str, MCPClient] = {}  # server_name → MCPClient
```

## MCP 工具发现与组装

### 工具池组装

```python
def assemble_tool_pool(BUILTIN_TOOLS, BUILTIN_HANDLERS) -> tuple[list[dict], dict]:
    """将内置工具与所有 MCP 工具整合到同一个工具池中。"""
    tools = list(BUILTIN_TOOLS)
    handlers = dict(BUILTIN_HANDLERS)
    
    for server_name, mcp_client in mcp_clients.items():
        safe_server = normalize_mcp_name(server_name)
        for tool_def in mcp_client.tools:
            safe_tool = normalize_mcp_name(tool_def["function"]["name"])
            # 命名空间格式：mcp__server__tool
            prefixed = f"mcp__{safe_server}__{safe_tool}"
            
            tools.append({
                "type": "function",
                "function": {
                    "name": prefixed,
                    "description": tool_def["function"].get("description", ""),
                    "parameters": tool_def["function"].get("parameters", {})
                }
            })
            
            # 通过闭包捕获 mcp_client 和 tool_name
            handlers[prefixed] = (
                lambda *, c=mcp_client, t=tool_def["function"]["name"], **kw: 
                    c.call_tool(t, kw)
            )
    
    return tools, handlers
```

**关键设计**：
- **命名空间隔离**：`mcp__{server}__{tool}` 格式避免工具名冲突
- **动态组装**：每次调用 `assemble_tool_pool` 时重新扫描已连接的 MCP 服务器
- **闭包陷阱解决**：使用 `lambda *, c=mcp_client, t=tool_name, **kw` 的默认参数方式捕获变量

### 名称标准化

```python
_DISALLOWED_CHARS = re.compile(r'[^a-zA-Z0-9_-]')

def normalize_mcp_name(name: str) -> str:
    """将 name 中除 a-z, A-Z, 0-9, - 和 _ 之外的字符替换为 _"""
    return _DISALLOWED_CHARS.sub("_", name)
```

**为什么需要标准化？**
LLM 看到的工具名必须是有效的标识符，不能包含空格、特殊字符等。标准化后的名称确保 LLM 能正确调用工具。

## 连接 MCP 服务器

```python
def connect_mcp(name: str) -> str:
    if name in mcp_clients:
        return f"MCP server '{name}' already connected."
    
    factory = MOCK_SERVERS.get(name)
    if not factory:
        available = ",".join(MOCK_SERVERS.keys())
        return f"Unknown server '{name}'. Available: {available}"
    
    mcp_client = factory()  # 创建对应的 MCP 服务器实例
    mcp_clients[name] = mcp_client
    return f"Connected to MCP server '{name}'."
```

## 内置 Mock Servers

当前实现中包含两个 Mock 服务器用于演示：

### Docs Server
```python
def _mock_server_docs():
    client = MCPClient("docs")
    client.register(
        tool_defs=[
            {"function": {"name": "search_docs", ...}},  # 搜索文档
            {"function": {"name": "get_version", ...}},  # 获取版本
        ],
        handlers={
            "search_docs": lambda query: f"[docs] Found 3 results for '{query}'",
            "get_version": lambda: "[docs] API v2.1.0"
        }
    )
    return client
```

### Deploy Server
```python
def _mock_server_deploy():
    client = MCPClient("deploy")
    client.register(
        tool_defs=[
            {"function": {"name": "trigger", ...}},  # 触发部署
            {"function": {"name": "status", ...}},   # 检查状态
        ],
        handlers={
            "trigger": lambda service: f"[deploy] triggered: {service}",
            "status": lambda service: f"[deploy] {service}: running (v1.4.2)"
        }
    )
    return client
```

**注意**：`trigger` 工具被标记为 `destructive`，在真实 MCP 服务器中需要用户审批。当前 Mock 实现未强制执行此限制（但 Hook 系统可以在 `PreToolUse` 阶段拦截）。

## 工具调用流程

```
LLM 发起工具调用: mcp__docs__search_docs
        │
        ▼
TOOLHANDLERS["mcp__docs__search_docs"]
        │
        ▼
lambda **kw: mcp_client.call_tool("search_docs", kw)
        │
        ▼
MCPClient.call_tool("search_docs", {"query": "..."})
        │
        ▼
handler("search_docs", **args)  → 返回结果
```

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `agent_loop.py` | 每轮循环调用 `assemble_tool_pool()` 动态组装工具池 |
| `tool_definitions.py` | MCP 工具合并到 `TOOLS` 中 |
| `hooks.py` | MCP 工具调用同样经过 Hook 管道（权限检查） |

## 设计要点

1. **命名空间**：`mcp__{server}__{tool}` 三层结构避免冲突
2. **懒加载**：只在调用 `assemble_tool_pool` 时才扫描连接的服务器
3. **Mock 演示**：当前用 Mock Server 演示 MCP 协议，真实集成只需替换为进程通信
4. **闭包正确性**：lambda 默认参数捕获防止 Python 闭包延迟绑定陷阱
5. **错误隔离**：单个 MCP 工具调用失败不影响其他工具
