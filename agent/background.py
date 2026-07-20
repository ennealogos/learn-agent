"""
后台任务管理：异步执行、结果收集。
"""

import json
import threading

from .tool_handlers import execute_tool

# ---------- 全局状态 ----------
_bg_counter = 0
background_tasks: dict[str, dict] = {}   # bg_id -> {tool_call_id, command, status}
background_results: dict[str, str] = {}  # bg_id -> output
background_lock = threading.Lock()


# ---------- 慢操作检测 ----------
def is_slow_operation(tool_name: str, tool_input: dict) -> bool:
    """回退启发式规则（主策略不可用时的备用方案）：判断是否为可能耗时 30s+ 的操作。"""
    if tool_name != "bash":
        return False
    cmd = tool_input.get("command", "").lower()
    slow_keywords = [
        "install", "build", "test", "deploy", "compile",
        "docker build", "pip install", "npm install",
        "cargo build", "pytest", "make"
    ]
    return any(kw in cmd for kw in slow_keywords)


def should_run_background(tool_name: str, tool_input: dict) -> bool:
    """判断工具是否应后台执行。模型显式标记优先，否则回退启发式规则。"""
    if tool_input.get("run_in_background"):
        return True
    return is_slow_operation(tool_name, tool_input)


# ---------- 后台执行 ----------
def start_background_task(tool_call) -> str:
    """在守护线程（主线程退出时，后台线程必须强制退出）中执行工具。
    返回后台任务 ID 作为工具调用占位符。
    """
    global _bg_counter
    _bg_counter += 1
    bg_id = f"bg_{_bg_counter:04d}"

    name = tool_call.function.name
    args = json.loads(tool_call.function.arguments)
    cmd = args.get("command", name)

    def worker():
        """后台工作线程：执行工具并更新结果。
        注意：后台任务目前仅支持 bash 命令（should_run_background 限制），
        MCP 工具不会进入后台执行路径，因此使用默认 TOOLHANDLERS 是安全的。
        """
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
    print(f"\033[33m> [background] dispatched {bg_id}: {cmd[:40]}\033[0m")
    return bg_id


def collect_background_results() -> list[str]:
    """以 task_notification 格式收集已完成的后台任务结果。"""
    with background_lock:
        ready_ids = [bid for bid, t in background_tasks.items()
                     if t["status"] == "completed"]

    notifications = []
    for bg_id in ready_ids:
        with background_lock:
            task = background_tasks.pop(bg_id)
            output = background_results.pop(bg_id, "")
        summary = output[:200] if len(output) > 200 else output
        notifications.append(
            f"<task_notification>\n"
            f"  <task_id>{bg_id}</task_id>\n"
            f"  <status>completed</status>\n"
            f"  <command>{task['command']}</command>\n"
            f"  <summary>{summary}</summary>\n"
            f"</task_notification>"
        )
        print(f"\033[32m> [background done] {bg_id}: "
              f"{task['command'][:40]} ({len(output)} chars)\033[0m")

    return notifications

def has_pending_background() -> bool:
    """非破坏性操作：当任何后台任务完成并等待收集结果时返回 True，邮箱轮询函数通过这个方法唤醒 lead"""
    with background_lock:
        return any(t["status"] == "completed" for t in background_tasks.values())
