from .config import MAILBOX_DIR
import time, json

# 消息总线
class MessageBus:
    """基于文件的消息总线（File-based message bus）。
    每个 Agent 都拥有一个 .jsonl 格式的收件箱（inbox）。
    读取是破坏性的（destructive read）：
    通过 read_text 读取消息后立即执行 unlink 删除文件，即消息会被消费（consume），读取后不会保留。"""

    def send(self, from_agent: str, to_agent: str, 
             content: str, msg_type: str = "message",
             metadata: dict = None):
        """向队友agent发送消息"""
        # 构建消息
        msg = {
            "from": from_agent,
            "to": to_agent,
            "content": content,
            "type": msg_type,
            "ts": time.time(),
        }
        if metadata:
            msg["metadata"] = metadata
        inbox = MAILBOX_DIR / f"{to_agent}.jsonl" # 接收 agent 的邮箱地址
        # 写入邮箱
        with open(inbox, "a") as f:
            f.write(json.dumps(msg) + "\n")
        print(f"\033[33m> [bus] {from_agent} → {to_agent}: "
              f"{content[:50]}\033[0m")
    
    def read_inbox(self, agent: str) -> list[dict]:
        """从指定的 agent 的邮箱中读取所有消息"""
        inbox = MAILBOX_DIR / f"{agent}.jsonl"
        if not inbox.exists():
            return []
        msgs = [json.loads(line) for line in inbox.read_text().splitlines() if line.strip()] # 读取所有消息
        inbox.unlink() # 消费文件：读取后立即删除
        return msgs
    
    def peek(self, agent: str) -> bool:
        """非破坏性检查：如果 Agent 的收件箱中存在未读消息，则返回 True。
        Lead 的收件箱轮询器利用该方法判断是否需要唤醒一次处理回合（turn），
        而无需读取或消费收件箱中的消息
        """
        inbox = MAILBOX_DIR / f"{agent}.jsonl"
        return inbox.exists() and inbox.stat().st_size > 0
    
BUS = MessageBus()
