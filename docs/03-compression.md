# 03 — 上下文压缩管线 (`compression.py`)

## 概述

`compression.py` 实现了**四级上下文压缩管线**，解决 LLM 上下文窗口有限的问题。每一级针对不同的上下文膨胀场景，从轻量到重量递减执行。

## 四级管线

```
原始消息列表
    │
    ▼
┌──────────────────────────────┐
│ L3: tool_result_budget()     │  大工具输出 → 落盘，仅保留预览
│     执行顺序：先做（减少后续处理数据量） │
└──────────────┬───────────────┘
               ▼
┌──────────────────────────────┐
│ L1: snip_compact()           │  消息数量超阈值 → 裁剪中间消息
│     保留头尾，保证 tool_call/tool_result 成对 │
└──────────────┬───────────────┘
               ▼
┌──────────────────────────────┐
│ L2: micro_compact()          │  旧工具结果过多 → 占位文本替换
│     只保留最近的 KEEP_RECENT 个完整结果 │
└──────────────┬───────────────┘
               ▼
┌──────────────────────────────┐
│ L4: compact_history()        │  总大小仍超限 → LLM 生成摘要
│     最深层的压缩，调用 LLM 理解对话内容 │
└──────────────┬───────────────┘
               ▼
         压缩后消息列表
```

**执行顺序的设计理由**：L3（大输出落盘）先执行，因为它删除的数据量最大，可以减少 L1/L2 需要处理的数据量。L4 作为最后手段，只有在前面三级都无法满足上下文限制时才触发。

---

## L1: `snip_compact()` — 消息裁剪

### 适用场景
对话历史中积累了过多消息（超过 50 条），但每条消息本身都不大。

### 算法
```python
def snip_compact(messages, max_messages=50):
    keep_head, keep_tail = 3, max_messages - 3
    head_end, tail_start = keep_head, len(messages) - keep_tail
    # ... 边界保护逻辑
    return (messages[:head_end]
            + [{"role": "user", "content": f"snipped {snipped} messages"}]
            + messages[tail_start:])
```

**策略**：保留头部 3 条（初始上下文）和尾部 47 条（最新上下文），中间消息用占位符替换。

### 边界保护
裁剪边界必须保证 `tool_call`（assistant 发起的工具调用）和 `tool_result`（对应的工具结果）**成对存在**，否则 LLM 会因为缺少工具结果而报错。

```python
# 头部边界：如果剪切位置的上一条是 tool_call，则跳过后续的 tool_result
if head_end > 0 and _message_has_tool_use(messages[head_end - 1]):
    while head_end < max_messages and _is_tool_result_message(messages[head_end]):
        head_end += 1

# 尾部边界：如果剪切位置是一条 tool_result，且上一条是 tool_call，则保留这一对
if (tail_start > 0 and tail_start < len(messages)
        and _is_tool_result_message(messages[tail_start])
        and _message_has_tool_use(messages[tail_start - 1])):
    tail_start -= 1
```

---

## L2: `micro_compact()` — 旧结果占位

### 适用场景
LLM 执行了大量工具调用（如 20 次 `read_file` 或 `glob`），每次返回的结果在历史中堆积。

### 算法
```python
def micro_compact(messages):
    tool_results = collect_tool_results(messages)
    if len(tool_results) <= KEEP_RECENT:
        return messages
    for msg in tool_results[:-KEEP_RECENT]:
        content = msg.get("content", "")
        if isinstance(content, str) and len(content) > 120:
            msg["content"] = "[Earlier tool result compacted. Re-run if needed.]"
    return messages
```

**策略**：只保留最近 `KEEP_RECENT` 个完整工具结果，其余的替换为占位文本。

**精妙之处**：
- 只压缩长度 > 120 字符的结果（短结果不占空间，保留完整信息）
- 占位文本提示"如需可重新执行"，保持了信息的可恢复性

---

## L3: `tool_result_budget()` — 大输出落盘

### 适用场景
某次工具调用产生了巨大输出（如 `cat` 一个大文件、`find /` 结果），单条消息就能撑爆上下文窗口。

### 算法
```python
def persist_large_output(tool_call_id, output):
    if len(output) <= PERSIST_THRESHOLD:
        return output
    path = TOOL_RESULTS_DIR / f"{tool_call_id}.txt"
    if not path.exists():
        path.write_text(output)
    return (
        f"<persisted-output>\n"
        f"Full output: {path}\n"
        f"Preview:\n{output[:2000]}\n"
        f"</persisted-output>"
    )
```

**策略**：将完整输出写入磁盘文件，上下文中只保留前 2000 字符的预览 + 文件路径。

**智能降级**：`tool_result_budget` 不是对所有消息都落盘，而是按大小排序，从最大的开始处理，直到本轮总大小不超标为止。

---

## L4: `compact_history()` — LLM 摘要

### 适用场景
前三级的"机械式"压缩仍然不足，对话语义过于丰富，需要 LLM 理解内容后才能有效压缩。

### 两步流程

**第一步：转录存档**
```python
def write_transcript(messages):
    path = TRANSCRIPT_DIR / f"transcript_{int(time.time())}.json"
    with path.open("w", encoding="utf-8") as f:
        for msg in messages:
            f.write(json.dumps(msg, default=str, ensure_ascii=False) + "\n")
    return path
```
完整对话被保存到 `.transcripts/` 目录，保证信息不丢失（可审计、可恢复）。

**第二步：LLM 摘要**
```python
def summarize_history(messages):
    prompt = (
        "Summarize this coding-agent conversation so work can continue.\n"
        "Preserve: 1. current goal, 2. key findings/decisions, 3. files read/changed, "
        "4. remaining work, 5. user constraints.\nBe compact but concrete.\n\n"
        f"{conversation}"
    )
    response = client.chat.completions.create(model=PRIMARY_MODEL, ...)
    return response.choices[0].message.content.strip()
```

**策略**：让 LLM 对对话历史做结构化摘要，保留 5 类关键信息。

**结果**：压缩后的新历史只包含一条消息：
```python
return [{"role": "user",
         "content": "[System Context: Conversation history has been compacted...]\n\nSummary:\n" + summary}]
```

---

## 响应式压缩 (`reactive_compact`)

除了主动压缩管线外，还有一个**被动触发**的压缩路径：

```python
def reactive_compact(messages):
    """响应式上下文压缩：API 抛出 prompt_too_long 时触发。"""
    write_transcript(messages)
    # ... 保留最近的几条消息作为上下文锚点 ...
    summary = summarize_history(messages)
    return [base_msg] + tail_messages
```

当 API 返回 `prompt_too_long` 错误时触发，由 `recovery.py` 中的错误检测逻辑调用。与主动压缩的区别是：
- 保留了最近几条消息（提供连续性上下文）
- 不依赖任何阈值判断（API 已经明确告诉我们超限了）

## 辅助函数

| 函数 | 用途 |
|------|------|
| `estimate_size(msgs)` | 估算上下文大小（字符数） |
| `_message_has_tool_use(msg)` | 判断是否为 LLM 工具调用请求 |
| `_is_tool_result_message(msg)` | 判断是否为工具调用结果 |
| `collect_tool_results(messages)` | 收集所有工具结果消息 |

## 设计要点

1. **渐进式压缩**：从无损失的（L3 落盘）到有损失的（L4 摘要），按成本递增排列
2. **完整性保护**：L1 的边界保护确保 tool_call/tool_result 成对
3. **信息可恢复**：L3 落盘到文件，L4 转录到 JSON，用户随时可以查看原始内容
4. **双重触发**：主动（管线上限检查）+ 被动（API 错误触发）
5. **幂等性**：每级压缩都返回新的消息列表，不会修改原始数据结构
