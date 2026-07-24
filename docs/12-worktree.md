# 12 — Git Worktree 隔离 (`worktree.py`)

## 概述

`worktree.py` 实现了基于 **Git Worktree** 的任务工作目录隔离。每个任务可以在独立的 Git 分支和目录中执行，互不干扰。

## 设计动机

在 Agent 系统中，多个任务可能同时进行（尤其是多队友场景）：
- 任务 A 在 `feature/api` 分支上修改 API 代码
- 任务 B 在 `fix/bug-123` 分支上修 bug

如果共享同一个工作目录，文件修改会互相冲突。**Worktree** 机制为每个任务创建独立的工作目录和分支。

## Git Worktree 原理

Git Worktree 允许在同一个仓库中创建多个工作目录，每个关联不同的分支：

```
主仓库 (.git)
├── main 分支 → /project (主工作目录)
├── wt/api-refactor 分支 → /project/.worktrees/api-refactor
├── wt/fix-bug 分支 → /project/.worktrees/fix-bug
└── wt/add-tests 分支 → /project/.worktrees/add-tests
```

**关键优势**：
- 共享同一个 `.git` 目录（不重复下载对象）
- 每个 Worktree 有独立的工作目录和分支
- 支持并行开发、测试

## 核心操作

### Worktree 创建

```python
def create_worktree(name: str, task_id: str = "") -> str:
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    path = WORKTREES_DIR / name
    if path.exists():
        return f"Worktree '{name}' already exists at {path}"
    
    # 创建新分支 + 工作目录
    ok, result = run_git(["worktree", "add", str(path), 
                          "-b", f"wt/{name}", "HEAD"])
    if not ok:
        return f"Git error: {result}"
    
    if task_id:
        bind_task_to_worktree(task_id, name)
    
    log_event("create", name, task_id)
    return f"Worktree '{name}' created at {path}"
```

**步骤**：
1. 验证名称合法性（正则 `^[A-Za-z0-9._-]{1,64}$`）
2. 基于 `HEAD` 创建新分支 `wt/{name}`
3. 在 `.worktrees/{name}` 创建工作目录
4. 可选：绑定到任务（`task.worktree = name`）
5. 记录创建事件到 `events.jsonl`

### 名称验证

```python
VALID_WT_NAME = re.compile(r'^[A-Za-z0-9._-]{1,64}$')

def validate_worktree_name(name: str) -> str | None:
    if not name:
        return "Worktree cannot be empty"
    if name == "." or name == "..":
        return f"'{name}' is not a valid worktree name"
    if not VALID_WT_NAME.match(name):
        return (f"Invalid worktree name '{name}': "
                "only letters, digits, dots, underscores, dashes (1-64 chars)")
    return None
```

**防御层级**：
- 空字符串 → 拒绝
- `.` / `..` → 拒绝（防止目录遍历攻击）
- 特殊字符 → 拒绝（防止命令注入）

### Worktree 删除

```python
def remove_worktree(name: str, discard_changes: bool = False) -> str:
    path = WORKTREES_DIR / name
    if not path.exists():
        return f"Worktree '{name}' not found"
    
    if not discard_changes:
        # 检查是否有未提交/未推送的修改
        files, commits = _count_worktree_changes(path)
        if files > 0 or commits > 0:
            return (f"Worktree '{name}' has {files} uncommitted file(s) "
                    f"and {commits} unpushed commit(s). "
                    f"Use discard_changes=true to force removal.")
    
    # 删除工作目录（git worktree remove --force）
    run_git(["worktree", "remove", str(path), "--force"])
    # 删除分支
    run_git(["branch", "-D", f"wt/{name}"])
    log_event("remove", name)
    return f"Worktree '{name}' removed"
```

**安全保护**：默认情况下，如果有未提交的修改或未推送的 commit，拒绝删除。需要显式设置 `discard_changes=true` 才能强制删除。

### Worktree 保留

```python
def keep_worktree(name: str) -> str:
    log_event("keep", name)
    return f"Worktree '{name}' kept for review (branch: wt/{name})"
```

`keep_worktree` 不做任何操作，只是记录保留事件。这给了 Agent 一个明确的方式表达"这个 Worktree 还需要保留用于审查"。

### 修改统计

```python
def _count_worktree_changes(path: Path):
    # 统计未提交的文件
    r1 = subprocess.run(["git", "status", "--porcelain"], cwd=path, ...)
    files = len([l for l in r1.stdout.strip().splitlines() if l.strip()])
    
    # 统计未推送的提交
    r2 = subprocess.run(["git", "log", "@{push}..HEAD", "--oneline"], cwd=path, ...)
    commits = len([l for l in r2.stdout.strip().splitlines() if l.strip()])
    
    return files, commits
```

使用 `git status --porcelain`（机器可读格式）和 `git log @{push}..HEAD` 分别统计未提交文件和未推送提交。

## 任务绑定

```python
def bind_task_to_worktree(task_id: str, worktree_name: str):
    task = load_task(task_id)
    task.worktree = worktree_name
    save_task(task)
```

将 Worktree 名称写入任务的 `worktree` 字段。当队友认领该任务时，自动切换到对应的 Worktree 目录。

## 事件日志

```python
def log_event(event_type: str, worktree_name: str, task_id: str = ""):
    event = {"type": event_type, "worktree": worktree_name,
             "task_id": task_id, "ts": time.time()}
    events_file = WORKTREES_DIR / "events.jsonl"
    with open(events_file, "a") as f:
        f.write(json.dumps(event) + "\n")
```

所有 Worktree 生命周期事件（create/keep/remove）记录到 `events.jsonl`，便于审计和调试。

## Git 命令执行

```python
def run_git(args: list[str]) -> tuple[bool, str]:
    try:
        r = subprocess.run(["git"] + args, cwd=WORKDIR,
                           capture_output=True, text=True, timeout=30)
        out = (r.stdout + r.stderr).strip()
        out = out[:5000] if out else "(no output)"
        return r.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, "Error: git timeout"
```

**安全措施**：
- 30 秒超时（防止 git 命令卡死）
- 输出截断至 5000 字符（防止大输出）
- 始终在 `WORKDIR`（主仓库）上下文中执行

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `tasks.py` | `bind_task_to_worktree()` 将 Worktree 绑定到任务 |
| `teammates.py` | 队友认领任务时自动切换 Worktree 目录 |
| `agent_loop.py` | Lead 通过热注入的工具管理 Worktree |

## 设计要点

1. **名称白名单**：只允许字母、数字、点、下划线、短横线，防止注入攻击
2. **分支前缀**：所有 Worktree 分支以 `wt/` 前缀命名，便于识别和管理
3. **安全删除**：默认阻止有未提交修改的删除，防止数据丢失
4. **事件可审计**：JSONL 格式的生命周期日志
5. **超时保护**：所有 Git 命令 30 秒超时
