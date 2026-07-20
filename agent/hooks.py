"""
Hook 系统与权限检查：拒绝列表 → 规则匹配 → 用户审批。
"""

import json

from .config import WORKDIR
from .terminal import safe_print


# ---------- Hook 注册表 ----------
# 四个事件生命周期：
#   UserPromptSubmit: 用户提交提示词之后，进入 LLM 之前（典型用途：输入验证，注入上下文）
#   PreToolUse:       工具执行之前（权限检查，日志记录）
#   PostToolUse:      工具调用之后（输出检查、副作用如自动 git add 等）
#   Stop:             循环即将退出时（收尾清理）
HOOKS = {
    "UserPromptSubmit": [],
    "PreToolUse": [],
    "PostToolUse": [],
    "Stop": []
}


def register_hook(event: str, callback):
    """注册一个 Hook 回调。"""
    HOOKS[event].append(callback)


def trigger_hooks(event: str, *args):
    """触发指定事件的所有 Hook。返回第一个非 None 值（用于阻断）。"""
    for callback in HOOKS[event]:
        output = callback(*args)
        if output is not None:
            return output
    return None


# ---------- 硬拒绝列表：绝对不允许执行的命令 ----------
DENY_LIST = [
    "rm -rf /", "sudo", "shutdown", "reboot",
    "mkfs", "dd if=", "> /dev/sda",
]


def check_deny_list(command: str) -> str | None:
    """检查命令是否命中拒绝列表。"""
    for pattern in DENY_LIST:
        if pattern in command:
            return f"Blocked: \"{pattern}\" is on the deny list."
    return None


# ---------- 规则匹配：描述什么时候需要询问用户，每条规则指定工具与检查条件 ----------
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


def check_rules(tool_name: str, args: dict) -> str | None:
    """检查工具调用是否命中权限规则。"""
    for rule in PERMISSION_RULES:
        if tool_name in rule["tools"] and rule["check"](args):
            return rule["message"]
    return None


# ---------- 用户审批 ----------
def ask_user(tool_name: str, args: dict, reason: str) -> str:
    """暂停等待用户确认。"""
    print(f"\n ⚠️ {reason}")
    print(f"    Tool: {tool_name}({args})")
    choice = input("    Allow? (Y/N) ").strip().lower()
    return "allow" if choice in ("y", "yes") else "deny"


# ---------- 将三道闸门串在一起 ----------
def permission_hook(tool_call) -> str | None:
    """PreToolUse Hook：硬拒绝 → 规则匹配 → 用户审批。"""
    # 硬拒绝
    args = json.loads(tool_call.function.arguments)
    if tool_call.function.name == "bash":
        reason = check_deny_list(args.get("command", ""))
        if reason:
            safe_print(f"\n ⛔️ {reason}")
            return reason

    # 规则匹配 → 用户审批
    reason = check_rules(tool_call.function.name, args)
    if reason:
        decision = ask_user(tool_call.function.name, args, reason)
        if decision == "deny":
            print("Permission denied by user.")
            return "Permission denied by user."

    return None


# ---------- 默认 Hook 回调 ----------
def context_inject_hook(query: str) -> str | None:
    """UserPromptSubmit：打印工作目录日志。"""
    safe_print(f"\033[90m> [HOOK] UserPromptSubmit: working in {WORKDIR}\033[0m")
    return None


def log_hook(tool_call):
    """PreToolUse：打印工具调用日志。"""
    args = json.loads(tool_call.function.arguments)
    name = tool_call.function.name
    if name == "bash":
        safe_print(f"\033[33m> bash$ {args.get('command')}\033[0m")
    elif name == "read_file":
        limit_info = f" (limit={args.get('limit')})" if args.get("limit") else ""
        safe_print(f"\033[33m> read_file: {args.get('path')}{limit_info}\033[0m")
    elif name == "write_file":
        safe_print(f"\033[33m> write_file: {args.get('path')}\033[0m")
    elif name == "edit_file":
        safe_print(f"\033[33m> edit_file: {args.get('path')}\033[0m")
    elif name == "glob":
        safe_print(f"\033[33m> glob: {args.get('pattern')}\033[0m")
    else:
        safe_print(f"\033[33m> {name}({args})\033[0m")


def large_output_hook(tool_call, output):
    """PostToolUse：大输出告警。"""
    if len(str(output)) > 100000:
        safe_print(f"[HOOK] ⚠️ Large output from {tool_call.function.name}.")


def summary_hook(messages: list) -> str | None:
    """Stop：打印会话结束时使用的工具调用次数统计。"""
    # 直接统计 messages 列表中，类型是字典且 role 为 tool 的元素个数
    tool_count = sum(1 for m in messages
                     if isinstance(m, dict) and m.get("role") == "tool")
    safe_print(f"\033[90m> [HOOK] Stop: session used {tool_count} tool calls\033[0m")
    return None  # return None = allow stop, return string = force continuation


# ---------- 注册默认 Hook ----------
register_hook("UserPromptSubmit", context_inject_hook)
register_hook("PreToolUse", permission_hook)
register_hook("PreToolUse", log_hook)
register_hook("PostToolUse", large_output_hook)
register_hook("Stop", summary_hook)
