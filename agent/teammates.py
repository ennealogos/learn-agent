import json, threading, time
from .mailbox import BUS
from .tool_handlers import SUB_TOOLHANDLERS
from .tool_definitions import SUB_TOOLS
from .config import (
    client, PRIMARY_MODEL, DEFAULT_MAX_TOKENS, WORKTREES_DIR
    )
from .hooks import trigger_hooks
from .protocol import _teammate_submit_plan
from .tasks import (
    scan_unclaimed_tasks, claim_task, list_tasks, complete_task, get_task, load_task
)
from pathlib import Path

IDLE_POLL_INTERVAL = 5 # 轮询间隔
IDLE_TIMEOUT = 60 # 空闲轮询最大时长

# 记录队友线程的状态
active_teammates: dict[str, bool] = {}

def make_send_message(from_agent: str):
    """向队友线程发送消息"""
    def _send(to: str, content: str, msg_type: str = "message"):
        BUS.send(from_agent, to, content, msg_type)
        return f"Send to {to}: {content[:40]}"
    return _send

def make_submit_plan(from_agent: str):
    def _submit(plan: str):
        return _teammate_submit_plan(from_agent, plan)
    return _submit


TEAMMATE_TOOLS = SUB_TOOLS + [
    {
        "type": "function",
        "function": {
            "name": "send_message",
            "description": "Send a message to another agent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {
                        "type": "string",
                        "description": "Target agent."
                    },
                    "content": {
                        "type": "string",
                        "description": "The content to send."
                    }
                },
                "required": ["to", "content"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "submit_plan",
            "description": "Submit a plan for Lead approval.",
            "parameters": {
                "type": "object",
                "properties": {
                    "plan": {
                        "type": "string",
                        "description": "the detail for the plan to submit."
                    }
                },
                "required": ["plan"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "List all tasks with status, owner, and dependencies.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_task",
            "description": "Get full details of a specific task by ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "string",
                        "description": "The id of task to get."
                    }
                },
                "required": ["task_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "claim_task",
            "description": "Claim a pending task. Sets owner, changes status to in_progress.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "string",
                        "description": "The id of task to claim."
                    }
                },
                "required": ["task_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "complete_task",
            "description": "Complete an in-progress task. Reports unblocked downstream tasks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "string",
                        "description": "The id of task to complete."
                    }
                },
                "required": ["task_id"]
            }
        }
    },
]

def spawn_teammate_thread(name: str, role: str, prompt: str) -> str:
    """主线程调用，在后台线程中启动一个队友线程，限制为最大执行10轮"""
    if name in active_teammates:
        return f"Teammate '{name}' already exists."
    
    system = (f"You are '{name}', a {role}. "
              f"Use tools to complete tasks. "
              f"Send results via send_message to 'lead'.")
    messages = [{"role": "system", "content": system}]

    def handle_inbox_message(name: str, msg: dict, messages: list) -> bool:
        """根据消息类型分发队友线程收到的消息，如果收到要求队友线程停止的消息， 返回 True"""
        msg_type = msg.get("type", "message")
        meta = msg.get("metadata", {})
        req_id = meta.get("request_id", "")

        # lead 发来的停止请求
        if msg_type == "shutdown_request":
            BUS.send(name, "lead", "Shutting down gracefully.",
                     "shutdown_response",
                     {"request_id": req_id, "approve": True})
            print(f"\033[35m> [protocol] {name} approved shutdown "
                  f"({req_id})\033[0m")
            return True # 停止队友线程的循环
        # lead 发来的关于队友线程提交的计划的回复
        if msg_type == "plan_approve_response":
            approve = meta.get("approve", False)
            if approve:
                messages.append({
                    "role": "user",
                    "content": f"[Plan approved] Proceed with the task."
                })
            else:
                messages.append({
                    "role": "user",
                    "content": f"[Plan rejected] Feedback: {msg['content']}"
                })
        return False

    def run():
        wt_ctx = {"path": None} # 用于追踪队友线程的当前工作目录
        def _wt_cwd() -> Path | None:
            p = wt_ctx["path"]
            return Path(p) if p else None
        
        def _run_list_tasks():
            tasks = list_tasks()
            if not tasks:
                return "No tasks."
            return "\n".join(f"{t.id}: {t.subject} [{t.status}]"
                            + (f" (worktree: {t.worktree})" if t.worktree else "")
                            for t in tasks) 
    
        def _run_claim_task(task_id: str):
            result =  claim_task(task_id, owner=name)
            if "Claimed" in result:
                # 如果认领的任务有规定的工作目录，设置为当前工作目录
                task = load_task(task_id)
                if task.worktree:
                    wt_ctx["path"] = str(WORKTREES_DIR / task.worktree)
                else:
                    wt_ctx["path"] = None
            return result
        
        def _run_complete_task(task_id: str):
            result = complete_task(task_id)
            wt_ctx["path"] = None
            return result
        
        def _run_get_task(task_id: str):
            return get_task(task_id)

        try:
            TEAMMATE_HANDLERS = SUB_TOOLHANDLERS | {"send_message": make_send_message(name)}
            TEAMMATE_HANDLERS["submit_plan"] = make_submit_plan(name)
            TEAMMATE_HANDLERS["list_tasks"] = _run_list_tasks
            TEAMMATE_HANDLERS["get_task"] = _run_get_task
            TEAMMATE_HANDLERS["complete_task"] = _run_complete_task
            TEAMMATE_HANDLERS["claim_task"] = _run_claim_task
            # 主线程的提示词注入，一般在初次启动时才会触发一次
            messages.append({"role": "user", "content": prompt})
            while True:
                if len(messages) <= 3:
                    messages.insert(0, {"role": "user", "content": f"<identity>You are {name}, {role}</identity>"})
                # 根据 lead 的消息决定合适关闭
                should_shutdown = False
                response_msg = None
                # work 阶段，最大10轮，防止子线程无限循环独占资源，设置一个强制切换
                for _ in range(10):
                    # 从自己的收件箱读取消息
                    inbox = BUS.read_inbox(name)
                    stopped = False
                    non_protocol = []
                    for msg in inbox:
                        if msg.get("type") in ("shutdown_request", "plan_approval_response"):
                            stopped = handle_inbox_message(name, msg, messages)
                            if stopped:
                                should_shutdown = True
                                break
                        else: # 非协议消息
                            non_protocol.append(msg)
                    if should_shutdown: # 退出循环
                        break # 从work 阶段 break 到外层while 循环
                    if non_protocol:
                        # 非协议消息添加到对话
                        messages.append({
                            "role": "user",
                            "content": f"<inbox>{json.dumps(non_protocol)}</inbox>"
                        })

                    # LLM turn
                    try:
                        response = client.chat.completions.create(
                            model=PRIMARY_MODEL,
                            messages=messages,
                            tools= TEAMMATE_TOOLS,
                            max_tokens=DEFAULT_MAX_TOKENS
                        )
                    except Exception as e:
                        break
                    # 追加回复到对话历史
                    response_msg = response.choices[0].message
                    dict_response_msg = response_msg.model_dump(exclude_none=True)
                    messages.append(dict_response_msg)

                    if response.choices[0].finish_reason != "tool_calls":
                        # 直接退出
                        break
                    else:
                        for tool_call in response_msg.tool_calls:
                            # 工具执行前的 Hook（权限检查等）
                            blocked_reason = trigger_hooks("PreToolUse", tool_call)
                            if blocked_reason:
                                messages.append({
                                    "role": "tool",
                                    "tool_call_id": tool_call.id,
                                    "content": blocked_reason
                                })
                                continue  # 被屏蔽，跳过工具执行
                            # 解析参数，从分发表中获取要调用的工具函数
                            args = json.loads(tool_call.function.arguments)
                            handler = TEAMMATE_HANDLERS.get(tool_call.function.name)

                            if handler:
                                # 执行工具
                                output = handler(**args)
                                # 工具执行后 Hook
                                trigger_hooks("PostToolUse", tool_call, output)
                                print(f"\033[90m> [temmate] ({name}) {tool_call.function.name}: {str(output)[:100]}\033[0m")
                            else:
                                # 防御机制：大模型有可能幻觉出一个不存在的工具，我们要把它接住
                                output = f"[temmate] ({name}) Error: Unknown tool \"{tool_call.function.name}\""
                                print(f"\033[31m> [temmate] ({name}) 未知工具: {tool_call.function.name}\033[0m")

                            # 将工具的执行结果添加到请求中（无论成功还是未知工具，都必须回传）
                            messages.append({
                                "role": "tool",
                                "tool_call_id": tool_call.id,
                                "content": str(output)
                            })
                if should_shutdown:
                    break # 从while True 中退出
                # Idle 阶段
                idle_result = idle_poll(name, messages, name, role)
                if idle_result == "shutdown":
                    break
                if idle_result == "timeout":
                    break
        finally:
            # 将最后的 LLM 消息发送给主线程
            summary = response_msg.content if response_msg else "Failed to start."
            BUS.send(name, "lead", summary, "result")
            active_teammates.pop(name, None)
            print(f"\033[32m> [teammate] {name} finished\033[0m")

    # 添加到活跃线程列表并启动线程
    active_teammates[name] = True
    threading.Thread(target=run, daemon=True).start()
    print(f"\033[36m> [teammate] {name} spawned as {role}\033[0m")
    return f"Teammate '{name}' spawned as {role}"


def run_spawn_teammate(name: str, role: str, prompt: str) -> str:
    """启动队友线程"""
    return spawn_teammate_thread(name, role, prompt)

def run_check_inbox(name: str) -> str:
    """lead 调用，检查对应的收件箱是否有消息"""
    msgs = BUS.read_inbox(name)
    if not msgs:
        return "(inbox empty)"
    lines = []
    for m in msgs:
        lines.append(f"[{m['from']}] {m['content'][:200]}")
    return "\n".join(lines)

def run_send_message(to: str, content: str, msg_type: str = "message") -> str:
    """lead 调用，向队友线程发送消息"""
    BUS.send("lead", to, content, msg_type)
    return f"Sent to {to}"

def idle_poll(agent_name: str, messages: list, name: str, role: str) -> str:
    """轮询60s，每5s查询一次是否有可以认领的任务，返回 'work', 'shutdown', 'timeout'."""
    for _ in range(IDLE_TIMEOUT // IDLE_POLL_INTERVAL):
        time.sleep(IDLE_POLL_INTERVAL)

        # 检查 inbox - 受限分发协议消息
        inbox = BUS.read_inbox(agent_name)
        if inbox:
            for msg in inbox:
                if msg.get("type") == "shutdown_request":
                    req_id = msg.get("metadata", {}).get("request_id", "")
                    BUS.send(name, "lead", "Shutting down gracefully.",
                             "shutdown_response",
                             {"request_id": req_id, "approve": True})
                    print(f"\033[35m> [protocol] {name} approved shutdown"
                          f"in idle ({req_id})\033[0m")
                    return "shutdown"
            # 非协议消息，注入提示词并返回 "work"
            messages.append({
                "role": "user",
                "content": f"<inbox>{json.dumps(inbox)}</inbox>"
            })
            print(f"\033[36m> [idle] {name} found inbox messages\033[0m")
            return "work"
        
        # 查看是否有可以认领的任务
        uncliamed = scan_unclaimed_tasks()
        if uncliamed:
            task = uncliamed[0] # 认领第一个任务
            result = claim_task(task["id"], agent_name)
            if "Claimed" in result:
                wt_info = ""
                if task.get("worktree"):
                    wt_path = WORKTREES_DIR / task["worktree"]
                    wt_info = f"\nWork directory: {wt_path}"
                messages.append({
                    "role": "user",
                    "content":  f"<auto-claimed>Task {task['id']}:"
                                f"{task['subject']}{wt_info}</auto-claimed>"
                })
                print(f"\033[32m> [idle] {name} auto-claimed: "
                      f"{task['subject']}\033[0m")
                return "work"
            print(f"\033[33m> [idle] {name} claim failed: "
                  f"{result}\033[0m")
    # 超时退出
    print(f"\033[31m> [idle] {name} timeout ({IDLE_TIMEOUT}s)\033[0m")
    return "timeout"

