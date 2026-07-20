"""
CLI 入口：交互式 Agent 对话循环。
启动方式：python main.py
"""

import threading, queue
import time

from agent.config import agent_lock
from agent.cron import has_cron_queue
from agent.hooks import trigger_hooks
from agent.agent_loop import (
    run_agent_turn_locked, init_session_context, session_context, session_history
)
from agent.mailbox import BUS
from agent.background import (
    has_pending_background, collect_background_results
)
from agent.teammates import active_teammates
from agent.terminal import safe_print, prompt_active
from agent.protocol import consume_lead_inbox

def queue_processor_loop():
    """当 Agent 空闲时，自动执行已触发的 Cron 定时任务。
    是一个守护线程，每 0.2 秒检查一次 cron 队列。
    若 agent_lock 未被持有（Agent 空闲）且有待处理任务，则获取锁并启动一轮 agent loop。
    """
    while True:
        time.sleep(0.2)
        if not has_cron_queue():  # 判断 cron_queue 队列中是否有等待被处理的任务
            continue
        if not agent_lock.acquire(blocking=False):  # 尝试获取锁，但不等待
            continue
        try:
            if not has_cron_queue():  # 防御性编程：再次检查
                continue
            print("\n\033[35m> [queue processor] delivering scheduled work\033[0m")
            # 获取到锁后，且已触发的定时任务队列中有任务待处理
            run_agent_turn_locked()
        finally:
            agent_lock.release()


if __name__ == "__main__":

    print("Agent Start!")
    print("输入问题，回车发送。输入 q 退出。\n")
    init_session_context()
    # 启动调度线程：若 agent 空闲（agent_lock 未被持有）且待处理队列中有任务存在，
    # 就获取锁并启动一轮 agent loop
    threading.Thread(target=queue_processor_loop, daemon=True).start()

    # 线程安全的队列
    events = queue.Queue()

    # 收集用户输入
    def input_reader():
        global prompt_active
        while True:
            try:
                prompt_active = True
                query = input("\033[36m Agent (input) >> \033[0m")
                prompt_active = False
            except (EOFError, KeyboardInterrupt):
                prompt_active = False
                events.put(("quit", None))
                return
            events.put(("user", query))

    def inbox_poller():
        # 每隔约 1 秒轮询一次，当异步结果准备好时唤醒 Lead，包括：
        #   - 来自队友（teammate）的收件箱消息（inbox messages）
        #   - 已完成的后台任务（completed background tasks）
        #
        # 不要依赖 active_teammates 作为判断条件：
        # 因为一个队友会先发送自己的处理结果，然后再将自己从注册表中移除，
        # 所以最终的消息可能会比它在注册表（registry）中的记录存在得更久。
        # 如果我们根据 active_teammates 中是否有该队友线程来判断是否唤醒 Lead的话，
        # 可能会出现：active_teammates 中已经没有该队友，但是收件箱有他发送的消息
        while True:
            time.sleep(1)
            if BUS.peek("lead"):
                events.put(("wake", "inbox"))
            elif has_pending_background():
                events.put(("wake", "background"))

    # 启动用户输入线程的邮箱轮询线程
    threading.Thread(target=input_reader, daemon=True).start()
    threading.Thread(target=inbox_poller, daemon=True).start()
    
    had_teammates = False

    while True:
        kind, payload = events.get()
        if kind in ("q", "exit", "quit"): 
            while not events.empty():
                events.get_nowait() # 退出时清空事件队列，防止退出被打断
            break
        if kind == "user":
            if payload.strip().lower() in ("q", "exit", "quit", ""): # 退出 agent
                break
            session_history.append({"role": "user", "content": payload})
            trigger_hooks("UserPromptSubmit", payload)  # 进入 LLM 之前，触发 hook
        else: # "wake"：队友线程发来消息或后台线程已经完成
            parts = []
            if payload == "inbox":
                inbox = consume_lead_inbox(route_protocol=True)
                if inbox:
                    parts.append("[Inbox]\n" + "\n".join(
                        f"From {m['from']} : {m['content'[:200]]}" for m in inbox
                    ))
            if payload == "background":
                parts = collect_background_results()
            if not parts:
                continue # 已经在之前的一次唤醒中处理了
            session_history.append({"role": "user", "content": "\n".join(parts)})
            print(f"\n\033[33m[wake: {payload} -> new turn]\033[0m")
        with agent_lock:
            # 启动核心循环
            run_agent_turn_locked()
        if active_teammates:
            had_teammates = True
        elif had_teammates and not BUS.peek("lead") and not has_pending_background():
            print("\033[32m[all teammates done]\033[0m")
            had_teammates = False
        print()
    print("Bye!")
