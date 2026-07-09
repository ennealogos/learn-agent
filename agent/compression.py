"""
四级上下文压缩管线：
  L1 (snip_compact):     消息数量超阈值 → 裁剪中间消息，保留头尾
  L2 (micro_compact):    工具结果过多 → 旧结果用占位文本压缩
  L3 (tool_result_budget): 单轮工具输出过大 → 大输出落盘持久化，仅保留预览
  L4 (compact_history):  总上下文超限 → 调用 LLM 生成对话摘要
"""

import json
import time

from .config import (
    CONTEXT_LIMIT, KEEP_RECENT, PERSIST_THRESHOLD,
    TOOL_RESULTS_DIR, TRANSCRIPT_DIR, PRIMARY_MODEL, client
)


# ---------- 辅助函数 ----------
def estimate_size(msgs) -> int:
    """估算上下文大小（字符数）。"""
    return len(str(msgs))


def _message_has_tool_use(msg) -> bool:
    """判断消息是否为 LLM 发起的工具调用请求。"""
    if msg.get("role") != "assistant":
        return False
    return bool(msg.get("tool_calls"))


def _is_tool_result_message(msg) -> bool:
    """判断消息是否为工具调用结果。"""
    return isinstance(msg, dict) and msg.get("role") == "tool"


# L1: 如果消息列表中的消息数量超出阈值，保留头部 3 条和尾部 max_messages-3 条，裁剪中间消息。
# 关键约束：保证裁剪边界不会将工具调用请求与对应的调用结果拆开（两者必须成对存在）。
def snip_compact(messages, max_messages=50):
    """消息数量超阈值时，裁剪中间消息，保留头尾。"""
    if len(messages) < max_messages:
        return messages

    keep_head, keep_tail = 3, max_messages - 3
    # 头部消息的结束标记和尾部消息的起始标记（裁剪边界）
    head_end, tail_start = keep_head, len(messages) - keep_tail

    # 如果要裁剪的边界是 LLM 的工具调用请求，下一条消息是工具调用结果，
    # 必须保证两者成对存在，而不是从中裁剪
    if head_end > 0 and _message_has_tool_use(messages[head_end - 1]):
        while head_end < max_messages and _is_tool_result_message(messages[head_end]):
            head_end += 1

    # 保证尾部裁剪边界也不会出现工具调用请求和工具调用结果被拆开
    if (tail_start > 0 and tail_start < len(messages)
            and _is_tool_result_message(messages[tail_start])
            and _message_has_tool_use(messages[tail_start - 1])):
        tail_start -= 1

    # 防御性判断：如果边界交叉，说明列表太短或全是连续工具调用，不进行裁剪
    if head_end > tail_start:
        return messages

    snipped = tail_start - head_end
    return (messages[:head_end]
            + [{"role": "user", "content": f"snipped {snipped} messages"}]
            + messages[tail_start:])


# ---------- L2: 旧工具结果占位压缩 ----------
def collect_tool_results(messages):
    """收集所有工具执行结果消息。"""
    return [msg for msg in messages
            if isinstance(msg, dict) and msg.get("role") == "tool"]


def micro_compact(messages):
    """对旧的工具调用结果进行占位压缩。"""
    tool_results = collect_tool_results(messages)
    if len(tool_results) <= KEEP_RECENT:
        return messages

    for msg in tool_results[:-KEEP_RECENT]:
        content = msg.get("content", "")
        if isinstance(content, str) and len(content) > 120:
            msg["content"] = "[Earlier tool result compacted. Re-run if needed.]"
    return messages


# ---------- L3: 大输出落盘持久化 ----------
def persist_large_output(tool_call_id, output):
    """将超大输出写入本地磁盘，只保留预览。"""
    if len(output) <= PERSIST_THRESHOLD:
        return output

    TOOL_RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = TOOL_RESULTS_DIR / f"{tool_call_id}.txt"
    if not path.exists():
        path.write_text(output)

    return (
        f"<persisted-output>\n"
        f"Full output: {path}\n"
        f"Preview:\n{output[:2000]}\n"
        f"</persisted-output>"
    )


def tool_result_budget(messages, max_bytes=2000):
    """控制最新一轮工具回执的总大小，超标则落盘。"""
    if not messages:
        return messages

    recent_tool_msgs = []
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "tool":
            recent_tool_msgs.append(msg)
        else:
            break

    def get_total_size(msgs):
        return sum(len(str(msg.get("content", ""))) for msg in msgs)

    total_size = get_total_size(recent_tool_msgs)
    if total_size <= max_bytes:
        return messages

    ranked = sorted(recent_tool_msgs,
                    key=lambda m: len(str(m.get("content", ""))), reverse=True)
    for msg in ranked:
        if total_size <= max_bytes:
            break
        content = str(msg.get("content", ""))
        if len(content) <= PERSIST_THRESHOLD:
            continue
        tid = msg.get("tool_call_id", "unknown")
        msg["content"] = persist_large_output(tid, content)
        total_size = get_total_size(recent_tool_msgs)

    return messages


# ---------- L4: LLM 全量摘要 ----------
def write_transcript(messages):
    """将完整对话历史追加到 JSON 文件。"""
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    path = TRANSCRIPT_DIR / f"transcript_{int(time.time())}.json"
    with path.open("w", encoding="utf-8") as f:
        for msg in messages:
            f.write(json.dumps(msg, default=str, ensure_ascii=False) + "\n")
    return path


def summarize_history(messages):
    """调用 LLM 对历史对话生成摘要。"""
    dialogue_lines = []
    for m in messages[-50:]:
        role = m.get("role", "unknown")
        content = str(m.get("content", ""))[:2000]
        dialogue_lines.append(f"{role}: {content}")

    conversation = "\n".join(dialogue_lines)

    prompt = (
        "Summarize this coding-agent conversation so work can continue.\n"
        "Preserve: 1. current goal, 2. key findings/decisions, 3. files read/changed, "
        "4. remaining work, 5. user constraints.\nBe compact but concrete.\n\n"
        f"{conversation}"
    )

    try:
        response = client.chat.completions.create(
            model=PRIMARY_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=8000
        )
        return response.choices[0].message.content.strip() or "(empty summary)"
    except Exception as e:
        print(f"\033[31m> [Summary Failed: {e}]\033[0m")
        return "(Summary generation failed due to API error.)"


def compact_history(messages):
    """生成摘要，返回纯净的新历史。"""
    if not messages:
        return []
    write_transcript(messages)
    summary = summarize_history(messages)
    return [{"role": "user",
             "content": "[System Context: Conversation history has been compacted to save tokens.]\n\nSummary:\n" + summary}]


def reactive_compact(messages):
    """响应式上下文压缩：API 抛出 prompt_too_long 时触发。"""
    write_transcript(messages)

    tail_start = max(0, len(messages) - 5)
    if (tail_start > 0 and tail_start < len(messages)
            and _is_tool_result_message(messages[tail_start])
            and _message_has_tool_use(messages[tail_start - 1])):
        tail_start -= 1

    summary = summarize_history(messages[:tail_start])
    return [{"role": "user",
             "content": f"[Reactive compact]\n\n{summary}"}] + messages[tail_start:]
