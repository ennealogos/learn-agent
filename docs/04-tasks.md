# 04 — 任务管理系统 (`tasks.py`)

## 概述

`tasks.py` 实现了完整的**任务生命周期管理**，包括：
- Task 数据类定义
- CRUD 操作（创建、读取、列表）
- 依赖图环检测（DFS）
- 状态机流转（pending → in_progress → completed）
- 下游任务自动解锁

## Task 数据类

```python
@dataclass
class Task:
    id: str               # 任务 ID，格式: task_{timestamp}_{random}
    subject: str          # 标题
    description: str      # 详细描述
    status: str           # pending | in_progress | completed
    owner: str | None     # 认领者（Agent 名称）
    blockedBy: list[str]  # 前置依赖任务 ID 列表
    worktree: str | None  # 绑定的 Worktree 名称
```

**存储**：每个 Task 序列化为 JSON 文件保存在 `.task/task_{id}.json`。

## 依赖图与环检测

### 问题背景

任务之间有依赖关系。例如：Task B 依赖 Task A 完成（`blockedBy: ["task_A_id"]`）。当用户设置依赖时，必须防止**循环依赖**：

```
Task A → Task B → Task C → Task A  ← 环！
```

### DFS 环检测算法

```python
def check_cycle(target_task_id: str, proposed_blockedBy: list[str]) -> bool:
    visiting: set[str] = set()   # 当前 DFS 路径上的节点
    visited: set[str] = set()    # 已确认无环节点（记忆化）

    def dfs(current_id: str) -> bool:
        if current_id == target_task_id:  # 回到起点 → 环
            return True
        if current_id in visiting:        # 其他路径的环
            return True
        if current_id in visited:         # 已确认安全
            return False

        visiting.add(current_id)
        task = load_task(current_id)      # 加载依赖节点的上游依赖
        for dep in task.blockedBy:
            if dfs(dep):
                return True
        visiting.remove(current_id)
        visited.add(current_id)           # 记忆化：此节点无环
        return False

    for dep_id in proposed_blockedBy:
        if dfs(dep_id):
            return True  # 存在环
    return False
```

**算法要点**：
- 使用三色标记法（`visiting` / `visited` / 未访问）
- 沿依赖链**向上追溯**（从被依赖者往上找），检查是否回到目标节点
- **记忆化**：已确认无环的节点不再重复遍历
- **在创建任务时调用**：`create_task()` 中先检测环，再写入磁盘

**为什么不是向下检测？**
因为依赖关系是"Task A 被 Task B 阻塞"，即边从 A → B（B 是上游）。要检测加入新依赖后是否形成环，需要从新依赖出发向上追溯，看是否会回到 A 自己。

---

## 状态机

```
                claim_task()
  ┌─────────┐ ────────────────► ┌──────────────┐
  │ pending │                   │ in_progress  │
  └─────────┘ ◄──────────────── └──────┬───────┘
                     (无回退)           │
                                  complete_task()
                                        │
                                        ▼
                                 ┌──────────────┐
                                 │  completed   │
                                 └──────────────┘
```

### 状态转换规则

| 当前状态 | 操作 | 结果 |
|---------|------|------|
| `pending` | `claim_task()` | 检查依赖 → `in_progress` |
| `pending` | `claim_task()` (依赖未满足) | 返回阻塞信息，状态不变 |
| `in_progress` | `complete_task()` | `completed` + 解锁下游 |
| `completed` | 任何操作 | 返回错误（已完成的任务不可修改） |

### `can_start()` — 前置依赖检查

```python
def can_start(task_id: str) -> bool:
    task = load_task(task_id)
    for dependency_id in task.blockedBy:
        if not _task_path(dependency_id).exists():  # 依赖任务不存在
            return False
        if load_task(dependency_id).status != "completed":  # 依赖未完成
            return False
    return True
```

**注意**：这里检查的是依赖任务文件是否存在**且**状态是否为 `completed`，两个条件必须同时满足。

### `complete_task()` — 下游解锁

```python
def complete_task(task_id: str) -> str:
    task = load_task(task_id)
    task.status = "completed"
    save_task(task)

    # 解锁下游任务
    unblocked = [t.subject for t in list_tasks()
                 if t.status == "pending" and t.blockedBy and can_start(t.id)]
    # ... 返回解锁信息
```

**连锁反应的设计**：完成一个任务后，自动检查所有 pending 任务，那些依赖已全部满足的任务会被标记为"已解锁"，但不会自动认领——需要 Agent 主动 `claim_task`。

---

## CRUD 操作

| 操作 | 函数 | 说明 |
|------|------|------|
| 创建 | `create_task(subject, description, blockedBy)` | 环检测 → 生成 ID → 写磁盘 |
| 读取 | `get_task(task_id)` | 返回 JSON 字符串 |
| 列表 | `list_tasks()` | 扫描 `.task/` 目录 |
| 认领 | `claim_task(task_id, owner)` | 依赖检查 → 状态转换 |
| 完成 | `complete_task(task_id)` | 状态转换 → 解锁下游 |

### 辅助函数

| 函数 | 用途 |
|------|------|
| `scan_unclaimed_tasks()` | 供队友自主认领：查找 pending + 依赖满足 + 无 owner 的任务 |
| `_task_path(task_id)` | 返回任务文件的 Path 对象 |
| `save_task(task)` / `load_task(task_id)` | 磁盘读写 |

---

## 与队友系统的互动

`scan_unclaimed_tasks()` 是**队友自主认领机制**的核心：

```python
def scan_unclaimed_tasks() -> list[dict]:
    """查找状态为 pending，依赖任务全部完成并且未被认领的任务"""
    unclaimed = []
    for f in sorted(TASKS_DIR.glob("task_*.json")):
        task = json.loads(f.read_text())
        if (task.get("status") == "pending"
                and not task.get("owner")
                and can_start(task["id"])):
            unclaimed.append(task)
    return unclaimed
```

队友在空闲时（IDLE 状态）每 5 秒钟扫描一次任务板，发现未认领且可执行的任务就自动认领。

## 设计要点

1. **持久化优先**：每次状态变更立即写入磁盘，系统崩溃后可恢复
2. **环检测在写入前**：防止将错误数据持久化
3. **DFS + 记忆化**：避免在大型依赖图上重复遍历
4. **单一状态流转**：只有正向流转（pending→in_progress→completed），无回退机制（简化设计）
5. **被动解锁**：完成时自动通知下游解锁，但不自动认领（保持 Agent 的自主决策权）
