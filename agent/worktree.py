import re, subprocess, time, json
from .config import WORKTREES_DIR, WORKDIR
from .tasks import load_task, save_task
from pathlib import Path

VALID_WT_NAME = re.compile(r'^[A-Za-z0-9._-]{1,64}$')

def validate_worktree_name(name: str) -> str | None:
    """返回错误信息 如果不合法，返回None，如果合法"""
    if not name:
        return "Worktree cannot be empty"
    if name == "." or name == "..":
        return f"'{name}' is not a valid worktree name"
    if not VALID_WT_NAME.match(name):
        return (f"Invalid worktree name '{name}':"
                "only letters, digits, dots, underscores, dashes (1-64 chars)")
    return None

def run_git(args: list[str]) -> tuple[bool, str]:
    """指定git命令，返回 (ok, output)"""
    try:
        r = subprocess.run(["git"] + args, cwd=WORKDIR,
                           capture_output=True, text=True, timeout=30)
        out = (r.stdout + r.stderr).strip()
        out = out[:5000] if out else "(no output)"
        return r.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, "Error: git timeout"
    
def log_event(event_type: str, worktree_name: str, task_id: str = ""):
    """记录worktree的生命周期到 WORKTREES_DIR 中的 events.jsonl"""
    event = {"type": event_type, "worktree": worktree_name,
             "task_id":task_id, "ts": time.time()}
    events_file = WORKTREES_DIR / "events.jsonl"
    with open(events_file, "a") as f:
        f.write(json.dumps(event) + "\n")

def create_worktree(name: str, task_id: str = "") -> str:
    """创建一个带有专用分支的git worktree，并可选地将其绑定到某个任务"""
    err = validate_worktree_name(name)
    if err:
        return f"Error: {err}"
    path = WORKTREES_DIR / name
    if path.exists():
        return f"Worktree '{name}' already exists at {path}"
    # 基于当前分支的最新提交后的内容，创建一个新的分支并创建一个链接到该分支的工作目录
    ok, result = run_git(["worktree", "add", str(path), "-b", f"wt/{name}", "HEAD"])
    if not ok:
        return f"Git error: {result}"
    if task_id:
        bind_task_to_worktree(task_id, name)
    log_event("create", name, task_id)
    print(f"\033[33m> [worktree] created: {name} at {path}\033[0m")
    return f"Worktree '{name}' created at {path}"

def bind_task_to_worktree(task_id: str, worktree_name: str):
    """将工作目录绑定到任务中的对应字段"""
    task = load_task(task_id)
    task.worktree = worktree_name
    save_task(task)
    print(f"\033[33m> [worketree bind] {task.subject} → worktree:{worktree_name}\033[0m")

def _count_worktree_changes(path: Path):
    """统计一个工作树中的 uncommitted 与 committed 文件"""
    try:
        r1 = subprocess.run(["git", "status", "--porcelain"],
                            cwd=path, capture_output=True, text=True,
                            timeout=10)
        files = len([l for l in r1.stdout.strip().splitlines() if l.strip()])
        r2 = subprocess.run(["git", "log", "@{push}..HEAD", "--oneline"],
                            cwd=path, capture_output=True, text=True, timeout=10)
        commits = len([l for l in r2.stdout.strip().splitlines() if l.strip()])
        return files, commits
    except Exception:
        return -1, -1
    
def remove_worktree(name: str, discard_changes: bool = False) -> str:
    """删除一个工作树，如果 discard_changes == True 则丢弃所有未提交的修改"""
    err = validate_worktree_name(name)
    if err:
        return err
    path = WORKTREES_DIR / name
    if not path.exists():
        return f"Worktree '{name}' not found"
    if not discard_changes:
        # 返回所有未提交的和已经提交的修改
        files, commits = _count_worktree_changes(path)
        if files < 0:
            return (f"Connot verify worktree '{name}' status. "
                    "Use discard_changes = True to force removal.")
        if files > 0 or commits > 0:
            return (f"Worktree '{name}' has {files} uncommitted file(s) "
                    f"and {commits} unpushed commit(s). "
                    "Use discard_changes=true to force removal, "
                    "or keep_worktree to preserve for review.")
    # 删除工作树
    ok1, _ = run_git(["worktree", "remove", str(path), "--force"])
    if not ok1:
        return f"Failed to remove worktree directory for '{name}'"
    # 删除分支
    run_git(["branch", "-D", f"wt/{name}"])
    log_event("remove", name)
    print(f"\033[33m> [worktree] removed: {name}\033[0m")
    return f"Worktree '{name}' removed"

def keep_worktree(name: str) -> str:
    """保留工作树和对应的分支"""
    err = validate_worktree_name(name)
    if err:
        return err
    log_event("keep", name)
    print(f"\033[36m> [worktree] kept: {name}\033[0m")
    return f"Worktree '{name}' kept for review (branch: wt/{name})"

# --------- 主线程工作树工具 -------------
def run_create_worktree(name: str, task_id: str = "") -> str:
    return create_worktree(name, task_id)

def run_remove_worktree(name: str, discard_changes: bool = False) -> str:
    return remove_worktree(name, discard_changes)

def run_keep_worktree(name: str) -> str:
    return keep_worktree(name)

