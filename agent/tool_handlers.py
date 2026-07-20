"""
工具处理函数：bash、文件读写、glob、todo 等核心工具的实现与分发映射。
"""

import glob as _glob
import json
import os
import subprocess
from pathlib import Path

from .config import WORKDIR, CURRENT_TODOS
from .cron import run_schedule_cron, run_list_crons, run_cancel_cron
from .tasks import (
    run_create_task, run_list_tasks, run_get_task,
    run_claim_task, run_complete_task
)
from .compression import compact_history
from .skills import load_skill


# ======================================================
#   核心工具实现
# ======================================================

def safe_path(p: str, cwd: Path = None) -> Path:
    """安全路径解析：将指定工作目录路径（若存在）与输入路径智能地拼接，确保目标路径在工作目录内。"""
    base = cwd or WORKDIR
    path = (base / p).resolve()           # 将拼接的路径解析为绝对路径
    try:
        path.relative_to(base)            # 如果计算出来的目标路径不在工作目录下，直接抛出异常
    except ValueError:
        raise ValueError(f"Path escape workspace: {p}")
    return path


def run_bash(command: str, cwd: Path = None, **kwargs) -> str:
    """执行 Shell 命令。
    kwargs 里面可能包含 {"run_in_background": True}，不用管它，直接执行原有逻辑。
    """
    dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]
    if any(d in command for d in dangerous):
        return "ERROR: dangerous command blocked!"

    try:
        result = subprocess.run(
            command,                          # 要执行的命令
            shell=True,                       # 传递给 shell 执行
            cwd=cwd or WORKDIR,               # 工作目录固定在当前工作目录执行
            capture_output=True,              # 捕获输出，而不是输出到终端
            text=True,                        # 将输出自动解码为字符串
            timeout=120                       # 防止卡死（120 秒超时）
        )
        out = (result.stdout + result.stderr).strip()
        return out[:50000] if out else "(no output)"  # 截断过长输出
    except subprocess.TimeoutExpired:
        return "ERROR: timeout!"
    except (FileNotFoundError, OSError) as e:
        return f"ERROR: {e}"


def run_read(path: str, offset: int = 0, limit: int | None = None, cwd: Path = None) -> str:
    """读取文件内容。offset: 起始行偏移，limit: 读取行数（可选）。"""
    try:
        # 读取安全路径指示的文件，并将其按换行符切分组成列表
        lines = safe_path(path, cwd).read_text().splitlines()
        total_lines = len(lines)

        # 处理 offset：跳过前 N 行
        if offset and offset > 0:
            lines = lines[offset:]

        if limit and limit < len(lines):
            # 如果传入的行数合法，则按该行数截断并添加提示信息（剩余行数）
            lines = lines[:limit]
            remaining = total_lines - (offset + limit)
            if remaining > 0:
                lines.append(f"... ({remaining} more lines)")

        return "\n".join(lines)
    except Exception as e:
        return f"ERROR: {e}"


def run_write(path: str, content: str, cwd: Path = None) -> str:
    """写入文件内容。父目录不存在时自动创建。"""
    try:
        file_path = safe_path(path, cwd)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content)
        return f"Write {len(content)} bytes to {path}."
    except Exception as e:
        return f"ERROR: {e}"


def run_edit(path: str, old_text: str, new_text: str) -> str:
    """替换文件中的精确文本（仅替换一次）。"""
    try:
        file_path = safe_path(path)
        text = file_path.read_text()
        if old_text not in text:
            return f"ERROR: text not found in {path}."
        file_path.write_text(text.replace(old_text, new_text))
        return f"Edited {path}"
    except Exception as e:
        return f"ERROR: {e}"


def run_glob(pattern: str) -> str:
    """在工作目录中按 glob 模式搜索文件。防止符号链接等方式引导出工作目录。"""
    try:
        result = []
        for match in _glob.glob(pattern, root_dir=WORKDIR):
            # 防止被符号链接等方式引导出工作目录
            if (WORKDIR / match).resolve().is_relative_to(WORKDIR):
                result.append(match)
        return "\n".join(result) if result else "(no matches)"
    except Exception as e:
        return f"ERROR: {e}"


def run_todo_write(todos: list) -> str:
    """更新当前任务列表。使用大模型输出的任务状态覆盖本地记录。"""
    global CURRENT_TODOS
    CURRENT_TODOS = todos
    lines = ["\n## Current Tasks"]
    for t in CURRENT_TODOS:
        # 为每个状态匹配一个合适的图标
        icon = {"pending": "⏸️", "in_progress": "➡️", "completed": "✅"}[t["status"]]
        lines.append(f" [{icon}]{t['content']}")
    print("\n".join(lines))
    return f"Updated {len(CURRENT_TODOS)} tasks."


# ======================================================
#   工具分发：根据 tool_call 对象找到对应的处理函数并执行
# ======================================================

def execute_tool(tool_call, toolhandlers=None) -> str:
    """执行工具并返回结果。从 TOOLHANDLERS 映射表中查找处理函数。
    toolhandlers 可选，不传则使用模块级 TOOLHANDLERS（兼容 background 等旧调用方）。
    """
    name = tool_call.function.name
    args = json.loads(tool_call.function.arguments)
    handlers = toolhandlers if toolhandlers is not None else TOOLHANDLERS
    handler = handlers.get(name)
    if handler:
        return handler(**args)
    print(f"Unknown tool: {name}")
    return f"Unknown tool: {name}"


# ======================================================
#   工具映射表
# ======================================================

# 基础工具映射（执行层工具 + cron + compact）
BASE_TOOLHANDLERS = {
    "bash": run_bash,
    "read_file": run_read,
    "write_file": run_write,
    "edit_file": run_edit,
    "glob": run_glob,
    "todo_write": run_todo_write,
    "load_skill": load_skill,
    "compact": compact_history,
    "schedule_cron": run_schedule_cron,
    "list_crons": run_list_crons,
    "cancel_cron": run_cancel_cron,
}

# 完整的工具映射（BASE + 任务系统 + 子代理）
TOOLHANDLERS = BASE_TOOLHANDLERS | {
    "task": None,  # 占位，实际由 agent_loop 中的 spawn_subagent 处理
    "create_task": run_create_task,
    "list_tasks": run_list_tasks,
    "get_task": run_get_task,
    "claim_task": run_claim_task,
    "complete_task": run_complete_task,
}

# 子代理可用工具名（纯执行层）
WORKER_TOOLS_NAMES = [
    "bash", "read_file", "write_file", "edit_file",
    "glob", "todo_write", "load_skill", "compact"
]

# 子代理工具映射
SUB_TOOLHANDLERS = {
    k: v for k, v in BASE_TOOLHANDLERS.items()
    if k in WORKER_TOOLS_NAMES
}
