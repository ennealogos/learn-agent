"""
Agent 主循环与子代理：核心对话循环、工具调用处理、上下文管理。
"""

import json
import time

from .config import (
    WORKDIR, PRIMARY_MODEL, DEFAULT_MAX_TOKENS, ESCALATED_MAX_TOKENS,
    MAX_RECOVERY_RETRIES, CONTINUATION_PROMPT, CONTEXT_LIMIT, client, agent_lock
)
from .cron import consume_cron_queue
from .memory import load_memories, extract_memories, consolidate_memories
from .hooks import trigger_hooks
from .prompts import get_system_prompt, update_context
from .compression import (
    tool_result_budget, snip_compact, micro_compact,
    compact_history, reactive_compact, estimate_size
)
from .background import (
    should_run_background, start_background_task,
    collect_background_results, background_tasks
)
from .recovery import RecoveryState, with_retry, is_prompt_too_long_error
from .tool_definitions import TOOLS, SUB_TOOLS
from .tool_handlers import TOOLHANDLERS, SUB_TOOLHANDLERS, execute_tool
from .teammates import (
    run_spawn_teammate, run_check_inbox, run_send_message
)
from .protocol import(
    run_request_plan, run_request_shutdown, run_review_plan
)
from .worktree import (
    run_create_worktree, run_keep_worktree, run_remove_worktree
)
from .mcp import (
    run_connect_mcp, assemble_tool_pool
)
from .terminal import safe_print

# ---------- 子代理系统提示词 ----------
SUB_SYSTEM = (
    f"You are a coding agent at {WORKDIR}. "
    "Complete the task you were given, then return a concise summary. "
    "Do not delegate further."  # 别再分派了
)

# ---------- 全局跟踪 ----------
rounds_since_todo = 0
MAX_REACTIVE_RETRIES = 1

# 当前会话状态
session_history: list = []
session_context: dict = {}
# 最新的工具 handlers（含 MCP），供 init_session_context 和 run_agent_turn_locked 使用
_current_handlers: dict = dict(TOOLHANDLERS)


# ======================================================
#   子代理
# ======================================================

def spawn_subagent(description: str, **kwargs) -> str:
    """启动子代理处理复杂子任务。子代理拥有干净的上下文，专注分配的任务。"""
    safe_print(f"\n\033[35m> [Sub-agent spawned]\033[0m")
    # 定义一个干净的上下文，让子代理专注分配到的任务
    messages = [
        {"role": "system", "content": SUB_SYSTEM},
        {"role": "user", "content": description}
    ]

    for _ in range(30):
        # 1. 调用 LLM
        response = client.chat.completions.create(
            model=PRIMARY_MODEL,
            tools=SUB_TOOLS,
            messages=messages,
            max_tokens=DEFAULT_MAX_TOKENS,
        )

        # 2. 获取模型的回复对象，将其清洗为纯净的字典
        response_msg = response.choices[0].message
        dict_response_msg = response_msg.model_dump(exclude_none=True)
        # 3. 将模型回复追加到请求中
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
            handler = SUB_TOOLHANDLERS.get(tool_call.function.name)

            if handler:
                # 执行工具
                output = handler(**args)
                # 工具执行后 Hook
                trigger_hooks("PostToolUse", tool_call, output)
                safe_print(f"\033[90m> [sub-agent] {tool_call.function.name}: {str(output)[:100]}\033[0m")
            else:
                # 防御机制：大模型有可能幻觉出一个不存在的工具，我们要把它接住
                output = f"[sub-agent] Error: Unknown tool \"{tool_call.function.name}\""
                safe_print(f"\033[31m> [sub-agent] 未知工具: {tool_call.function.name}\033[0m")

            # 将工具的执行结果添加到请求中（无论成功还是未知工具，都必须回传）
            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": str(output)
            })

    safe_print(f"\033[35m> [Sub-agent done]\033[0m")
    # 返回总结
    return response_msg.content or "Sub-agent finished without final text."


# 将主线程依赖工具注入 TOOLHANDLERS（解决循环导入）
TOOLHANDLERS["task"] = spawn_subagent
TOOLHANDLERS["spawn_teammate"] = run_spawn_teammate
TOOLHANDLERS["send_message"] = run_send_message
TOOLHANDLERS["check_inbox"] = run_check_inbox
TOOLHANDLERS["request_shutdown"] = run_request_shutdown
TOOLHANDLERS["request_plan"] = run_request_plan
TOOLHANDLERS["review_plan"] = run_review_plan
TOOLHANDLERS["create_worktree"] = run_create_worktree
TOOLHANDLERS["keep_worktree"] = run_keep_worktree
TOOLHANDLERS["remove_worktree"] = run_remove_worktree
TOOLHANDLERS["connect_mcp"] = run_connect_mcp



# ======================================================
#   主循环
# ======================================================

def agent_loop(messages: list, context: dict) -> dict:
    """Agent 主循环：对话 → 工具调用 → 错误恢复 → 上下文压缩。
    每一轮循环包含：上下文压缩（L1-L4）、定时任务注入、LLM 调用、
    输出截断恢复、工具执行与 Hook 触发、后台任务管理。
    """
    global rounds_since_todo, _current_handlers

    # 为当前轮对话注入相关记忆
    memories_content = load_memories(messages)
    # 找到最新一条消息（用于记忆注入位置）
    memory_turn = len(messages) - 1 if messages and isinstance(messages[-1].get("content"), str) else None
    # 动态组装工具池：基础工具 + mcp 工具
    tools, handlers = assemble_tool_pool(TOOLS, TOOLHANDLERS)
    _current_handlers = handlers
    # 构建系统提示词
    system = get_system_prompt(context)
    state = RecoveryState()
    max_tokens = DEFAULT_MAX_TOKENS

    while True:
        # 在进行上下文压缩前，保存当前消息列表的快照，以便后续的记忆提取
        messages_snapshot = [dict(m) for m in messages]

        # ---- 四级上下文压缩管线 ----
        # L3: 大输出持久化（先做 L3 减少后续处理的数据量）
        messages[:] = tool_result_budget(messages)
        # L1: 压缩中间上下文（消息数量超阈值时裁剪中间）
        messages[:] = snip_compact(messages)
        # L2: 旧工具结果占位压缩
        messages[:] = micro_compact(messages)
        # L4: 消息总长度仍超阈值，触发 LLM 摘要
        if estimate_size(messages) > CONTEXT_LIMIT:
            safe_print("[auto compact]")
            messages[:] = compact_history(messages)

        # Nag 提醒：模型连续三轮没调用 todo_write，自动注入一条提醒
        if rounds_since_todo >= 3 and messages:
            messages.append({
                "role": "user",
                "content": "<reminder>Update your todos.</reminder>"
            })
            rounds_since_todo = 0

        # 处理到时的定时任务：将已触发的 cron job 注入到对话中
        fired = consume_cron_queue()
        for job in fired:
            messages.append({"role": "user", "content": f"[Scheduled] {job.prompt}"})
            safe_print(f"\033[35m> [inject cron] {job.prompt[:50]}\033[0m")

        try:
            # 构建请求消息列表（深拷贝避免污染原始列表）
            request_messages = [dict(m) for m in messages]
            # 保证本轮注入的记忆不会留在历史消息列表中污染消息上下文
            if memories_content and memory_turn is not None and memory_turn < len(messages):
                request_messages[memory_turn] = {
                    **messages[memory_turn],
                    "content": memories_content + "\n\n" + messages[memory_turn]["content"]
                }
            # 无论前面有没有注入记忆，把 System 塞在最开头
            request_messages.insert(0, {"role": "system", "content": system})

            # 1. 调用 LLM（带指数退避重试）
            response = with_retry(
                lambda mt=max_tokens, mdl=state.current_model:
                client.chat.completions.create(
                    model=mdl,
                    messages=request_messages,
                    tools=tools,
                    max_tokens=mt
                ),
                state=state
            )
        except Exception as e:
            # 提示词超出限制 → 响应式上下文压缩
            if is_prompt_too_long_error(e):
                if not state.has_attempted_reactive_compact:
                    messages[:] = reactive_compact(messages)
                    state.has_attempted_reactive_compact = True
                    continue
                # 已经尝试过压缩了，再次压缩无意义
                print("\033[31m> [unrecoverable] still too long after compact\033[0m")
                messages.append({"role": "assistant", "content": "[Error] Context too large, cannot continue."})
                return context

            # 无法恢复的错误
            name = type(e).__name__
            print(f"\033[31m> [unrecoverable] {name}: {str(e)[:100]}\033[0m")
            messages.append({"role": "assistant", "content": f"[Error] {name}: {str(e)[:200]}"})
            return context

        # ---- 输出 token 达到限制的处理 ----
        finish_reason = response.choices[0].finish_reason
        if finish_reason == "length":
            # 策略 1：升级输出 token 限制
            if not state.has_escalated:
                state.has_escalated = True
                max_tokens = ESCALATED_MAX_TOKENS
                safe_print(f"\033[33m> [max_tokens] escalating "
                      f"{DEFAULT_MAX_TOKENS} -> {ESCALATED_MAX_TOKENS}\033[0m")
                continue

            # 策略 2：保存已输出内容，让模型继续输出（续写）
            truncated_message = response.choices[0].message.model_dump(exclude_none=True)
            messages.append(truncated_message)
            if state.truncated_recovery_count < MAX_RECOVERY_RETRIES:
                messages.append({"role": "user", "content": CONTINUATION_PROMPT})
                state.truncated_recovery_count += 1
                safe_print(f"\033[33m> [max_tokens] continuation "
                      f"{state.truncated_recovery_count}/{MAX_RECOVERY_RETRIES}\033[0m")
                continue
            print("\033[31m> [max_tokens] recovery limit reached\033[0m")
            return context

        # 2. 获取模型的回复对象，将其清洗为纯净的字典
        response_msg = response.choices[0].message
        dict_response_msg = response_msg.model_dump(exclude_none=True)
        # 3. 将模型回复追加到请求中
        messages.append(dict_response_msg)

        # 4. 终止信号检查：如果不是要求调用工具，说明任务完成，退出循环
        if response.choices[0].finish_reason != "tool_calls":
            force = trigger_hooks("Stop", messages)
            if force:
                messages.append({"role": "user", "content": force})
                continue

            # 检查是否有还在跑的后台任务
            if background_tasks:
                safe_print("\033[36m> [Agent Waiting] 存在运行中的后台任务，等待中...\033[0m")
                time.sleep(3)  # 轮询间隔，避免疯狂空转吃满 CPU
                # 尝试收集结果
                bg_notifications = collect_background_results()
                if bg_notifications:
                    # 拿到结果了，进入下一轮循环，LLM 被重新唤醒
                    messages.append({
                        "role": "user",
                        "content": "System Notification: Background task completed!\n" + "\n".join(bg_notifications)
                    })
                    continue
                else:
                    # 还没跑完，显式注入一条等待提示
                    messages.append({
                        "role": "user",
                        "content": "System Notification: Background tasks are still running. Please continue to wait."
                    })
                    continue

            # 使用保存的快照提取记忆
            extract_memories(messages_snapshot)
            # 如果记忆文件超过阈值，合并重复和过时的项
            consolidate_memories()
            return context

        rounds_since_todo += 1

        # 5. 模型要求调用工具
        for tool_call in response_msg.tool_calls:
            # LLM 要求调用 compact 时，触发 compact_history 压缩上下文
            if tool_call.function.name == "compact":
                messages[:] = compact_history(messages)
                messages.append({"role": "user", "content": "Compacted. Conversation history has been summarized."})
                break  # 结束这轮调用，根据压缩后的上下文重新开始

            # 工具执行前的 Hook（权限检查、日志记录）
            blocked_reason = trigger_hooks("PreToolUse", tool_call)
            if blocked_reason:
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": blocked_reason
                })
                continue  # 被屏蔽，跳过工具执行

            # 解析参数
            args = json.loads(tool_call.function.arguments)

            # 检查是否需要转为后台执行
            if should_run_background(tool_call.function.name, args):
                bg_id = start_background_task(tool_call)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": f"[Background task {bg_id} started] "
                               f"Command: {args.get('command', '')}. "
                               f"Result will be available when complete."
                })
            else:
                output = execute_tool(tool_call, handlers)
                # 工具执行后 Hook
                trigger_hooks("PostToolUse", tool_call, output)
                print(str(output)[:200])  # 输出部分结果到终端
                if tool_call.function.name == "todo_write":
                    rounds_since_todo = 0

                # 将工具的执行结果添加到请求中（无论成功还是未知工具，都必须回传）
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": str(output)
                })
            if tool_call.function.name == "connect_mcp":
                tools, handlers = assemble_tool_pool(TOOLS, TOOLHANDLERS)
                _current_handlers = handlers

        # 每轮查看后台任务是否完成
        bg_notifications = collect_background_results()
        if bg_notifications:
            messages.append({
                "role": "user",
                "content": "System Notification: Background task completed!\n" + "\n".join(bg_notifications)
            })

        # 每轮重新评估上下文状态
        context = update_context(context, messages, list(handlers.keys()))
        system = get_system_prompt(context)
        # 循环继续，LLM 就能看到工具调用的输出了


# ======================================================
#   辅助函数
# ======================================================

def print_latest_assistant_text(messages: list):
    """打印最新一条 Assistant 消息中的文本内容（适用于 DeepSeek/OpenAI 格式）。
    在 DeepSeek 中，content 要么是字符串，要么是 None（当仅有工具调用时）。
    """
    if not messages:
        return
    msg = messages[-1]
    # 确保是一条字典格式的消息，且角色是 assistant
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        return
    content = msg.get("content")
    # 只要 content 存在且是字符串，就直接打印
    if content and isinstance(content, str):
        print(content.strip())


def run_agent_turn_locked():
    """执行一轮 agent loop。调用者必须持有 agent_lock。"""
    global session_context
    assert agent_lock.locked(), "agent_lock must be held!"
    session_context = agent_loop(session_history, session_context)
    session_context = update_context(session_context, session_history, list(_current_handlers.keys()))
    print_latest_assistant_text(session_history)
    print()


def init_session_context():
    """初始化会话上下文。"""
    global session_context
    session_context = update_context({}, [], list(_current_handlers.keys()))

