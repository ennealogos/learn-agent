"""
系统提示词组装：动态构建、上下文缓存。
"""

import json

from .config import WORKDIR, MEMORY_INDEX
from .terminal import safe_print


PROMPT_SECTIONS = {
    "identity": "You are a coding agent, Act, don't explain.",
    "workspace": f"Working directory: {WORKDIR}",
    "memory": "Relevant memories are injected below when available.",
}

_last_context_key = None
_last_prompt = None


def assemble_system_prompt(context: dict) -> str:
    """基于当前上下文状态动态组装提示词。"""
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


def get_system_prompt(context: dict) -> str:
    """缓存包装器：仅在上文状态变化时重新组装。"""
    global _last_context_key, _last_prompt

    key = json.dumps(context, sort_keys=True, ensure_ascii=False, default=str)
    if key == _last_context_key and _last_prompt:
        safe_print("\033[90m> [cache hit] system prompt unchanged!\033[0m")
        return _last_prompt

    _last_context_key = key
    _last_prompt = assemble_system_prompt(context)

    loaded = ["identity", "workspace"]
    if context.get("memories"):
        loaded.append("memories")
    safe_print(f"\033[32m> [assembled] sections: {','.join(loaded)}\033[0m")
    return _last_prompt


def update_context(context: dict, messages: list, tool_handler_keys: list) -> dict:
    """更新上下文状态：可用工具、工作目录、记忆索引和连接的mcp 服务器。"""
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
        "mcp_servers": mcp_servers # 已经连接的mcp server
    }
