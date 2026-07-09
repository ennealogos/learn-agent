from .mailbox import BUS
from dataclasses import dataclass, field
import time, random

# 多 agent 之间通信的统一化

@dataclass
class ProtocolState:
    request_id: str # 用于匹配请求与回复的 id
    type: str   # 消息类型
    sender: str # 消息发送方
    target: str # 消息接收方
    status: str # 消息状态 pending | approved | rejected
    payload: str    # 消息的具体内容
    created_at: float = field(default_factory=time.time)    # 时间戳

peding_requests: dict[str, ProtocolState] = {} # 已发送的请求状态 request_id -> ProtocolState

def new_request() -> str:
    """创建新的请求id"""
    return f"req_{random.randint(0, 999999):06d}"

def match_response(response_type: str, request_id: str, approve: bool):
    """将回复消息与请求通过 request_id 关联，验证回复消息的类型与请求的类型是否匹配"""
    state = peding_requests.get(request_id)
    if not state:
        print(f"\033[31m> [protocol] unknown request_id: {request_id}\033[0m")
        return
    if state.type == "shutdown" and response_type != "shutdown_response":
        print(f"\033[31m> [protocol] type mismatch: expected shutdown_response, "
              f"got {response_type}\033[0m")
    if state.type == "plan_approval" and response_type != "plan_approval_response":
        print(f"\033[31m> [protocol] type mismatch: expected shutdown_response, "
              f"got {response_type}\033[0m")
        return
    if state.status != "pending":
        print(f"\033[33m> [protocol] {request_id} already {state.status}, "
              f"ignoring duplicate\033[0m")
        return
    state.status = "approved" if approve else "rejected"
    icon = "✓" if approve else "✗"
    color = "32" if approve else "31"
    print(f"\033[{color}m> [protocol] {state.type} {icon} "
          f"({request_id}: {state.status})\033[0m")
    
def consume_lead_inbox(route_protocol: bool = True) -> list[dict]:
    """读取 Lead 的收件箱。对协议响应进行路由处理，并返回读取的所有消息。
    该函数同时被 run_check_inbox() 和主循环调用，
    以避免消息在未经过协议路由处理的情况下就被消费（读取并删除）。"""
    # 读取主线程收到的消息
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

