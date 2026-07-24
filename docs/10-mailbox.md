# 10 — 消息总线 (`mailbox.py`)

## 概述

`mailbox.py` 实现了**基于文件的消息总线（MessageBus）**，是 AIAgent 多 Agent 通信的底层基础设施。每个 Agent 拥有一个 `.jsonl` 格式的收件箱文件。

## 设计动机

在多 Agent 协作中，Lead 和 Teammate 运行在**不同线程**中，需要一种线程安全的通信方式。直接使用线程队列（`queue.Queue`）不够灵活——消息需要持久化、可追溯、支持多种消息类型。

**解决方案**：基于文件的消息总线。简单、可靠、易于调试（可以直接 `cat` 查看消息）。

## 核心实现

```python
class MessageBus:
    """基于文件的消息总线（File-based message bus）。
    每个 Agent 都拥有一个 .jsonl 格式的收件箱（inbox）。
    读取是破坏性的（destructive read）：
    通过 read_text 读取消息后立即执行 unlink 删除文件。"""

    def send(self, from_agent: str, to_agent: str,
             content: str, msg_type: str = "message",
             metadata: dict = None):
        msg = {
            "from": from_agent,
            "to": to_agent,
            "content": content,
            "type": msg_type,
            "ts": time.time(),
        }
        if metadata:
            msg["metadata"] = metadata
        inbox = MAILBOX_DIR / f"{to_agent}.jsonl"
        with open(inbox, "a") as f:
            f.write(json.dumps(msg) + "\n")

    def read_inbox(self, agent: str) -> list[dict]:
        inbox = MAILBOX_DIR / f"{agent}.jsonl"
        if not inbox.exists():
            return []
        msgs = [json.loads(line) for line in inbox.read_text().splitlines() if line.strip()]
        inbox.unlink()  # 破坏性读取：读后即删
        return msgs

    def peek(self, agent: str) -> bool:
        inbox = MAILBOX_DIR / f"{agent}.jsonl"
        return inbox.exists() and inbox.stat().st_size > 0
```

## 消息格式

每条消息是一个 JSON 行（JSONL 格式）：

```json
{
    "from": "lead",
    "to": "alice",
    "content": "请检查 schema.sql 文件",
    "type": "message",
    "ts": 1720000000.123,
    "metadata": {
        "request_id": "req_123456"
    }
}
```

**字段说明**：
- `from` / `to`：发送方和接收方的 Agent 名称
- `content`：消息正文
- `type`：消息类型（`message` / `shutdown_request` / `plan_approval_request` / ...）
- `ts`：时间戳
- `metadata`：可选的附加数据（如 `request_id` 用于协议匹配）

## 关键设计决策

### 1. 破坏性读取（Destructive Read）

```python
inbox.unlink()  # 读取后立即删除文件
```

**为什么？**
- 避免重复消费：消息被读出后不应再次出现
- 简化状态管理：不需要跟踪"已读/未读"标记
- 并发安全：多个线程不可能同时读到同一条消息

**代价**：
- 如果读取后程序崩溃，消息将丢失（这是可接受的权衡——Agent 系统容忍消息丢失）
- 必须先把所有消息读入内存再处理

### 2. 追加写入（Append-Only）

```python
with open(inbox, "a") as f:
    f.write(json.dumps(msg) + "\n")
```

**为什么？**
- 线程安全：多个线程可以安全地同时追加写入
- 简单可靠：不会出现部分写入（每行是完整的 JSON 对象）
- 可恢复：即使发送过程中出现错误，已写入的消息不受影响

### 3. Peek vs Read

```python
# peek: 非破坏性检查（只检查是否存在消息）
BUS.peek("lead")  # → True/False

# read_inbox: 破坏性读取（读后删除）
BUS.read_inbox("lead")  # → [msg1, msg2, ...]
```

**使用场景**：
- `peek`：`inbox_poller` 每秒检查一次是否有新消息，有则唤醒主循环
- `read_inbox`：主循环被唤醒后，通过 `consume_lead_inbox()` 实际读取消息

### 4. 单例模式

```python
BUS = MessageBus()  # 模块级单例
```

所有模块通过 `from agent.mailbox import BUS` 获取同一个实例，保证消息在同一命名空间中流转。

## 数据流示例

```
Teammate Alice                     Lead
     │                               │
     ├─ BUS.send("alice", "lead",   │
     │   "schema.sql 已创建")        │
     │   → 写入 lead.jsonl           │
     │                               │
     │                          ┌────▼──────────────────┐
     │                          │ inbox_poller (1s间隔) │
     │                          │ BUS.peek("lead")→True │
     │                          │ events.put("wake")     │
     │                          └───────────────────────┘
     │                               │
     │                          ┌────▼──────────────┐
     │                          │ consume_lead_inbox │
     │                          │ BUS.read_inbox()   │
     │                          │ → [{msg...}]       │
     │                          │ → unlink lead.jsonl│
     │                          └────────────────────┘
```

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `teammates.py` | 队友线程通过 `BUS.send()` 发消息给 Lead |
| `protocol.py` | 协议消息通过 `BUS` 发送和接收 |
| `main.py` | `inbox_poller` 通过 `BUS.peek()` 轮询新消息 |
| `agent_loop.py` | 通过 `consume_lead_inbox()` 读取协议消息 |

## 设计要点

1. **文件即队列**：不依赖消息队列中间件，纯文件系统实现
2. **JSONL 格式**：每行独立 JSON，支持追加写入和流式读取
3. **破坏性读取**：简化状态管理，以可恢复性换取简单性
4. **自然序列化**：JSON 格式直接可读，方便调试（`cat .mailbox/lead.jsonl`）
5. **单实例**：全局 `BUS` 单例，所有 Agent 共享同一通信空间
