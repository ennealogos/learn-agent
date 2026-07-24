# 09 — 协议系统 (`protocol.py`)

## 概述

`protocol.py` 定义了 **Lead Agent 与 Teammate Agent 之间的结构化通信协议**。它是团队协作的"语言规范"，确保双方对请求-响应有统一的语义理解。

## 设计动机

在多 Agent 协作中，简单的纯文本消息传递存在以下问题：
- **无法追踪请求状态**：发出一条请求后，不知道对方是否处理、何时回复
- **消息类型混乱**：普通消息、关闭请求、计划审批混在一起，难以区分
- **匹配困难**：哪个回复对应哪个请求？需要手动关联

**解决方案**：基于 `request_id` 的结构化协议 + `ProtocolState` 状态机。

## 核心数据结构

```python
@dataclass
class ProtocolState:
    request_id: str    # 请求唯一 ID，用于匹配请求与回复
    type: str          # 消息类型: shutdown | plan_approval
    sender: str        # 发起方
    target: str        # 接收方
    status: str        # pending | approved | rejected
    payload: str       # 请求的具体内容
    created_at: float  # 创建时间戳
```

**全局请求追踪**：
```python
pending_requests: dict[str, ProtocolState] = {}
```

## 支持的协议消息

### 1. Shutdown 协议（关闭队友）

```
Lead                           Teammate
  │                               │
  ├─ shutdown_request ──────────►│
  │  (request_id: req_xxx)       │
  │                               ├─ 处理优雅关闭
  │◄────────── shutdown_response ─┤
  │  (request_id: req_xxx,       │
  │   approve: true)             │
  │                               │
  ├─ match_response()            │
  │   status → "approved"        │
```

**Lead 端**：
```python
def run_request_shutdown(teammate: str) -> str:
    req_id = new_request_id()
    pending_requests[req_id] = ProtocolState(
        request_id=req_id, type="shutdown",
        sender="lead", target=teammate,
        status="pending", payload=""
    )
    BUS.send("lead", teammate, "Please shut down gracefully.",
             "shutdown_request", {"request_id": req_id})
    return f"Shutdown request sent to {teammate} (req: {req_id})"
```

**Teammate 端**（收到 `shutdown_request` 后）：
```python
if msg_type == "shutdown_request":
    BUS.send(name, "lead", "Shutting down gracefully.",
             "shutdown_response",
             {"request_id": req_id, "approve": True})
    return True  # 停止队友线程循环
```

### 2. Plan Approval 协议（计划审批）

```
Teammate                       Lead
  │                               │
  ├─ plan_approval_request ─────►│
  │  (request_id: req_xxx,       │
  │   plan: "我要修改 schema...") │
  │                               ├─ run_review_plan()
  │◄─── plan_approve_response ───┤
  │  (request_id: req_xxx,       │
  │   approve: true/false,       │
  │   feedback: "可以但要加索引")  │
  │                               │
  ├─ 批准 → 执行计划              │
  └─ 拒绝 → 等待修改建议          │
```

**Teammate 端提交计划**：
```python
def _teammate_submit_plan(from_name: str, plan: str) -> str:
    req_id = new_request_id()
    pending_requests[req_id] = ProtocolState(
        request_id=req_id, type="plan_approval",
        sender=from_name, target="lead",
        status="pending", payload=plan,
    )
    BUS.send(from_name, "lead", plan, "plan_approval_request",
             {"request_id": req_id})
    return f"Plan submitted ({req_id}). Waiting for approval..."
```

**Lead 端审查**：
```python
def run_review_plan(request_id: str, approve: bool, feedback: str = "") -> str:
    state = pending_requests.get(request_id)
    if not state:
        return f"Request {request_id} not found."
    if state.status != "pending":
        return f"Request {request_id} already {state.status}."
    
    state.status = "approved" if approve else "rejected"
    BUS.send("lead", state.sender, feedback or ("Approved" if approve else "Rejected"),
             "plan_approve_response",
             {"request_id": request_id, "approve": approve})
    return f"Plan {'approved' if approve else 'rejected'} ({request_id})"
```

## 请求-响应匹配

```python
def match_response(response_type: str, request_id: str, approve: bool):
    state = pending_requests.get(request_id)
    if not state:
        print(f"[protocol] unknown request_id: {request_id}")
        return
    
    # 类型验证
    if state.type == "shutdown" and response_type != "shutdown_response":
        print(f"[protocol] type mismatch...")
        return
    
    # 状态验证（防止重复处理）
    if state.status != "pending":
        print(f"[protocol] {request_id} already {state.status}, ignoring duplicate")
        return
    
    # 更新状态
    state.status = "approved" if approve else "rejected"
```

**防御性编程**：
- 未知 `request_id` → 忽略
- 回复类型不匹配 → 忽略
- 已处理的请求 → 忽略重复回复

## 收件箱消息的路由

```python
def consume_lead_inbox(route_protocol: bool = True) -> list[dict]:
    msgs = BUS.read_inbox("lead")
    if not msgs:
        return []
    if route_protocol:
        for msg in msgs:
            meta = msg.get("metadata", {})
            req_id = meta.get("request_id", "")
            msg_type = msg.get("type", "")
            if req_id and msg_type.endswith("_response"):
                approve = meta.get("approve", False)
                match_response(msg_type, req_id, approve)
    return msgs
```

**关键设计**：
- 协议消息（以 `_response` 结尾的类型）自动路由到 `match_response`
- 非协议消息返回给上层处理
- 同时被 `run_check_inbox()` 和主循环调用，避免消息在路由前被消费

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `mailbox.py` | `BUS.send()` / `BUS.read_inbox()` 发送和接收协议消息 |
| `teammates.py` | 队友线程使用协议请求/响应进行通信 |
| `agent_loop.py` | 主循环调用 `consume_lead_inbox()` 处理收到的协议消息 |

## 设计要点

1. **request_id 全局唯一**：`f"req_{random.randint(0, 999999):06d}"` 保证匹配精确
2. **类型安全**：每种协议消息有严格的前缀命名约定（`_request` / `_response`）
3. **状态不可逆**：`pending → approved/rejected`，不支持回退
4. **超时不处理**：当前实现不处理超时（依赖于 Agent 的判断能力）
5. **协议即约定**：本质上是软约束（Agent 间的约定），而非代码强制（Agent 可以选择不遵守）
