import re

class MCPClient:
    """通过 MCP server 发现并调用工具"""
    def __init__(self, name: str):
        self.name = name
        self.tools: list[dict] = []
        self._handlers: dict[str, callable] = {}

    def register(self, tool_defs: list[dict], handlers: dict[str, callable]):
        self.tools = tool_defs
        self._handlers = handlers

    def call_tool(self, tool_name: str, args: dict) -> str:
        handler = self._handlers.get(tool_name)

        if not handler:
            return f"MCP error: unknown tool '{tool_name}'"
        try:
            return handler(**args)
        except Exception as e:
            return f"MCP error: {e}"

# 已连接的MCP服务器
mcp_clients: dict[str, MCPClient] = {}

_DISALLOWED_CHARS = re.compile(r'[^a-zA-Z0-9_-]')

def normalize_mcp_name(name: str) -> str:
    """标准化MCP名称，将 name 中除 a-z，A-z, 0-9,以及'-'和'_'之外的字符替换为'_'"""
    return _DISALLOWED_CHARS.sub("_", name)

def _mock_server_docs():
    client = MCPClient("docs")
    client.register(
        tool_defs=[
            {
                "type": "function",
                "function": {
                    "name": "search_docs",
                    "description": "Search documentation. (readOnly)",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                            }
                        },
                        "required": ["query"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_version",
                    "description": "Get API version. (readOnly)",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                }
            }
        ],
        handlers={
            "search_docs": lambda query: f"[docs] Found 3 result for '{query}'",
            "get_version": lambda: "[docs] API v2.1.0"
        }
    )
    return client

def _mock_server_deploy():
    client = MCPClient("deploy")
    client.register(
        tool_defs=[
            {
                "type": "function",
                "function": {
                    "name": "trigger",
                    "description": "Trigger a deployment. (destructive — requires approval in real CC)",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "service": {
                                "type": "string",
                            }
                        },
                        "required": ["service"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "status",
                    "description": "Check deployment status. (readOnly)",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "service": {
                                "type": "string",
                            }
                        },
                        "required": ["service"]
                    }
                }
            }
        ],
        handlers={
            "trigger": lambda service: f"[deploy] triggered: {service}",
            "status": lambda service: f"[deploy] {service}; running (v1.4.2)",
        }
    )
    return client

MOCK_SERVERS = {
    "docs": _mock_server_docs,
    "deploy": _mock_server_deploy
}

def connect_mcp(name: str) -> str:
    if name in mcp_clients:
        return f"MCP server '{name}' already connected."
    factory = MOCK_SERVERS.get(name)
    if not factory: # 想要连接的server不存在
        available = ",".join(MOCK_SERVERS.keys())
        return f"Unknown server '{name}'. Available: {available}"
    mcp_client = factory() # 创建对应的mcp server
    mcp_clients[name] = mcp_client # 加入已连接列表
    tool_names = [t["function"]["name"] for t in mcp_client.tools]
    print(f"\033[31m> [mcp] connected: {name} → {tool_names}\033[0m")
    return (f"Connected to MCP server '{name}'. "
            f"Discovered {len(mcp_client.tools)} tools: {', '.join(tool_names)}")

def run_connect_mcp(name: str) -> str:
    return connect_mcp(name)



def assemble_tool_pool(BUILTIN_TOOLS, BUILTIN_HANDLERS) -> tuple[list[dict], dict]:
    """将内置工具（builtin tools）与所有 MCP 工具整合到同一个工具池中。"""
    tools = list(BUILTIN_TOOLS)
    handlers = dict(BUILTIN_HANDLERS)
    for server_name, mcp_client in mcp_clients.items():
        safe_server = normalize_mcp_name(server_name)
        for tool_def in mcp_client.tools:
            safe_tool = normalize_mcp_name(tool_def["function"]["name"])
            prefixed = f"mcp__{safe_server}__{safe_tool}"
            # 规范工具的名称，并将描述和参数加入综合的工具池中
            tools.append({
                "type": "function",
                "function": {
                    "name": prefixed,
                    "description": tool_def["function"].get("description", ""),
                    "parameters": tool_def["function"].get("parameters", {})
                }
            })
            handlers[prefixed] = (
                lambda *, c=mcp_client, t=tool_def["function"]["name"], **kw: c.call_tool(t, kw)
            )
    return tools, handlers
