import json, threading
from .mailbox import BUS
from .tool_handlers import SUB_TOOLHANDLERS
from .tool_definitions import SUB_TOOLS
from .config import (
    client, PRIMARY_MODEL, DEFAULT_MAX_TOKENS
    )
from .hooks import trigger_hooks

# 记录队友线程的状态
active_teammates: dict[str, bool] = {}

def make_send_message(from_agent: str):
    """向队友线程发送消息"""
    def _send(to: str, content: str, msg_type: str = "message"):
        BUS.send(from_agent, to, content, msg_type)
        return f"Send to {to}: {content[:40]}"
    return _send


TEAMMATE_TOOLS = SUB_TOOLS + [{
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
}]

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
        if msg_type == "plan_approval_response":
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
        try:
            TEAMMATE_HANDLERS = SUB_TOOLHANDLERS | {"send_message": make_send_message(name)}
            messages.append({"role": "user", "content": prompt})
            # 根据 lead 的消息决定合适关闭
            shutdown_requested = False
            response_msg = None
            while not shutdown_requested:
                # 从自己的收件箱读取消息
                inbox = BUS.read_inbox(name)
                should_stop = False
                non_protocol = []
                if inbox:
                    # 添加到对话
                    messages.append({
                        "role": "user",
                        "content": f"<inbox>{json.dumps(inbox)}</inbox>"
                    })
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
                    break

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
