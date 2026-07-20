"""
任务管理系统：Task 数据类、CRUD、依赖图环检测、状态机。
"""

import json
import random
import time
from dataclasses import dataclass, asdict

from .config import TASKS_DIR


@dataclass
class Task:
    """任务类：记录一个任务的基本信息与当前状态。"""
    id: str               # 任务 ID
    subject: str          # 标题（主题）
    description: str      # 任务描述
    status: str           # pending | in_progress | completed
    owner: str | None     # agent name（用于多 agent 场景）
    blockedBy: list[str]  # 前置任务列表（本任务被列表中的任务阻塞，只有列表中的任务都完成了，本任务才可以开始）
    worktree: str | None = None # 绑定工作目录

# ---------- 内部辅助 ----------
def _task_path(task_id: str):
    """返回指定任务的本地记录文件路径。"""
    return TASKS_DIR / f"{task_id}.json"


def save_task(task: Task):
    """保存任务到磁盘。"""
    _task_path(task.id).write_text(json.dumps(asdict(task), indent=2))


def load_task(task_id: str) -> Task:
    """从磁盘读取指定任务。"""
    return Task(**json.loads(_task_path(task_id).read_text()))


# ---------- 环检测 ----------
def check_cycle(target_task_id: str, proposed_blockedBy: list[str]) -> bool:
    """
    检查如果给 target_task_id 分配 proposed_blockedBy 依赖是否会形成环。
    使用 DFS 沿依赖链向上追溯，检测是否会回到自身。
    返回 True 表示有环，False 表示安全。
    """
    visiting: set[str] = set()   # 当前 DFS 路径上正在访问的节点
    visited: set[str] = set()    # 已经彻底遍历过且确认无环的节点

    def dfs(current_id: str) -> bool:
        # 如果顺着依赖链往上找，又找到了我们要修改的目标任务，说明成环了！
        if current_id == target_task_id:
            return True
        # 遇到了当前路径上正在访问的节点，说明别的支线也存在环（防御性编程）
        if current_id in visiting:
            return True
        # 已经检查过的安全节点，直接跳过，节省性能
        if current_id in visited:
            return False

        visiting.add(current_id)

        # 加载当前节点的依赖（上游）
        if _task_path(current_id).exists():
            task = load_task(current_id)
            deps = task.blockedBy
        else:
            deps = []  # 依赖的任务文件不存在，自然没有更上游的依赖了

        # 递归沿着依赖链继续往上游找
        for dep in deps:
            if dfs(dep):
                return True

        # 这个节点的所有上游都查完了，没环，标记为安全
        visiting.remove(current_id)
        visited.add(current_id)
        return False

    # 遍历我们想要添加的每一个新依赖，看看它们的老祖宗里有没有 target_task_id
    for dep_id in proposed_blockedBy:
        if dfs(dep_id):
            return True
    return False


# ---------- CRUD ----------
def create_task(subject: str, description: str = "",
                blockedBy: list[str] | None = None) -> Task:
    """创建一个任务，并自动保存于磁盘，返回创建的 Task。
    包含环检测：若新依赖会导致循环依赖，则抛出 ValueError。
    """
    # 1. 先生成 ID
    task_id = f"task_{int(time.time())}_{random.randint(0, 9999):04d}"
    blockedBy = blockedBy or []

    # 2. 写入磁盘前，进行环检测
    if check_cycle(task_id, blockedBy):
        raise ValueError(
            f"Task creation failed: "
            f"Adding dependencies {blockedBy} creates a circular dependency!"
        )

    # 3. 安全，正常创建并保存
    task = Task(
        id=task_id,
        subject=subject,
        description=description,
        status="pending",
        owner=None,
        blockedBy=blockedBy
    )
    save_task(task)
    return task


def list_tasks() -> list[Task]:
    """扫描任务文件夹，获取所有任务。"""
    return [Task(**json.loads(p.read_text()))
            for p in sorted(TASKS_DIR.glob("task_*.json"))]


def get_task(task_id: str) -> str:
    """以 JSON 字符串格式返回指定任务内容。"""
    task = load_task(task_id)
    return json.dumps(asdict(task), indent=2)


# ---------- 状态机 ----------
def can_start(task_id: str) -> bool:
    """检查指定任务的前置任务是否都已完成。"""
    task = load_task(task_id)
    for dependency_id in task.blockedBy:
        if not _task_path(dependency_id).exists():
            return False
        if load_task(dependency_id).status != "completed":
            return False
    return True


def claim_task(task_id: str, owner: str = "agent") -> str:
    """认领任务：pending → in_progress，返回认领信息。
    会检查依赖任务是否都已完成，未满足则返回阻塞信息。
    """
    task = load_task(task_id)
    if task.status != "pending":
        return f"Task: {task_id} is {task.status}, can't claim!"
    if task.owner:
        return f"Task {task_id} already owned by {task.owner}"
    if not can_start(task_id):
        # 依赖任务不存在或未完成
        deps = [d for d in task.blockedBy
                if not _task_path(d).exists() or load_task(d).status != "completed"]
        missing = [d for d in task.blockedBy if not _task_path(d).exists()] 
        parts = []
        if deps: parts.append(f"blocked by: {deps}")
        if missing: parts.append(f"missing deps: {missing}")
        return "Cannot start - " + ",".join(parts)

    task.owner = owner
    task.status = "in_progress"
    save_task(task)
    print(f"\033[36m> [claim] {task.subject} -> in_progress (owner: {owner})\033[0m")
    return f"Claimed {task.id} ({task.subject})"


def complete_task(task_id: str) -> str:
    """完成任务：in_progress → completed，并触发依赖图的连锁反应（解锁下游）。
    只有 in_progress 状态的任务才能完成。
    """
    task = load_task(task_id)
    if task.status != "in_progress":
        return f"Task: {task.id} is {task.status}, can't complete."

    task.status = "completed"
    save_task(task)

    # 解锁下游任务（处于 pending 状态，有前置依赖，且现在可以启动的任务）
    unblocked = [t.subject for t in list_tasks()
                 if t.status == "pending" and t.blockedBy and can_start(t.id)]

    print(f"\033[32m> [complete] {task.subject} ✓\033[0m")
    msg = f"Completed {task.id} ({task.subject})"
    if unblocked:
        msg += f"\nUnblocked: {','.join(unblocked)}"
        print(f"\033[33m> [unblocked] {', '.join(unblocked)}\033[0m")
    return msg

def scan_unclaimed_tasks() -> list[dict]:
    """查找状态为 pending ，依赖任务全部完成并且未被认领的任务"""
    unclaimed = []
    for f in sorted(TASKS_DIR.glob("task_*.json")):
        task = json.loads(f.read_text())
        if (task.get("status") == "pending"
                and not task.get("owner")
                and can_start(task["id"])):
            unclaimed.append(task)
    return unclaimed


# ---------- LLM 工具包装（供 Tool Handler 分发调用） ----------
def run_create_task(subject: str, description: str = "",
                    blockedBy: list[str] | None = None) -> str:
    """LLM 工具：根据给定信息创建任务并返回任务创建信息给 LLM。"""
    task = create_task(subject, description, blockedBy)
    deps = f" (blocked by: {','.join(blockedBy)})" if blockedBy else ""
    print(f"\033[34m> [create] {task.subject}, [dependencies] {blockedBy}\033[0m")
    return f"Created {task.id}: [subject] {task.subject}, [dependencies] {blockedBy}"


def run_list_tasks(**kwargs) -> str:
    """LLM 工具：列出所有任务。kwargs 防御性接收 LLM 可能幻觉出的参数。"""
    tasks = list_tasks()
    if not tasks:
        return "No tasks. Use create_task to add."
    lines = []
    for t in tasks:
        icon = {"pending": "○", "in_progress": "●",
                "completed": "✓"}.get(t.status, "?")
        deps = f" (blockedBy: {', '.join(t.blockedBy)})" if t.blockedBy else ""
        owner = f" [{t.owner}]" if t.owner else ""
        lines.append(f"  {icon} {t.id}: {t.subject} "
                     f"[{t.status}]{owner}{deps}")
    return "\n".join(lines)


def run_get_task(task_id: str) -> str:
    """LLM 工具：获取任务详情。"""
    try:
        return get_task(task_id)
    except FileNotFoundError:
        return f"Error: Task {task_id} not found!"


def run_claim_task(task_id: str) -> str:
    """LLM 工具：认领任务。"""
    return claim_task(task_id, owner="agent")


def run_complete_task(task_id: str) -> str:
    """LLM 工具：完成任务。"""
    return complete_task(task_id)
