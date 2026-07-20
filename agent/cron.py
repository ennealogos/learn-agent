"""
Cron 定时调度系统：CronJob 数据类、表达式解析/验证、持久化、调度线程。
"""

import json
import random
import threading
import time
from dataclasses import dataclass, asdict
from datetime import datetime

from .config import DURABLE_PATH
from .terminal import safe_print

# ======================================================
# Cron 表达式说明（五段式）：
# 分钟  小时  日  月  星期
#  *    *    *   *   *      每分钟
#  0    9    *   *   *      每天早上 9:00
# */5   *    *   *   *      每 5 分钟
#  0    9    *   *  1-5     工作日早上 9:00
# ======================================================


@dataclass
class CronJob:
    """定时任务数据类"""
    id: str
    cron: str          # "0 9 * * *" 设定的时间
    prompt: str        # 启动时需要注入的提示词
    recurring: bool    # True: 重复触发  False: 一次性触发
    duarable: bool     # True: 写入磁盘持久化

# ---------- 全局状态 ----------
scheduled_jobs: dict[str, CronJob] = {}   # 等待触发的任务
cron_queue: list[CronJob] = []             # 调度队列（已触发，待处理）
cron_lock = threading.Lock()              # 调度队列锁
_last_fired: dict[str, str] = {}          # job_id → "YYYY-MM-DD HH:MM"，防止同分钟重复触发


# ---------- Cron 字段匹配 ----------
def _cron_field_matches(field: str, value: int) -> bool:
    """判断 Cron 字段是否与指定时间值匹配。
    field：传入的 Cron 字段字符串，例如 "*/5"。
    value：系统当前的真实时间值（例如，当前是第几分钟，范围是 0 到 59）。
    """
    if field == "*":
        return True
    if field.startswith("*/"):          # 判断是否以 "*/" 开始，代表每（几分钟 / 几天等）
        step = int(field[2:])           # 去除 "*/"
        return step > 0 and value % step == 0  # 判断当前时间是否到了指定模式的时间
    if "," in field:                    # 多值匹配，如 "0,15,30,45" 表示在第 0/15/30/45 分钟触发
        return any(_cron_field_matches(f.strip(), value) for f in field.split(","))
    if "-" in field:                    # 范围匹配，如 "1-5" 代表 1 到 5 分钟触发
        low, high = field.split("-", 1)
        return int(low) <= value <= int(high)
    return value == int(field)


def cron_matches(cron_expr: str, dt: datetime) -> bool:
    """检查一个五段式 Cron 表达式是否与给定时间匹配。
    遵循标准 Cron 语义：当"日（DOM）"和"星期（DOW）"字段都受到约束时，
    两者采用逻辑或（OR）关系——满足其一即可触发。
    """
    fields = cron_expr.strip().split()      # 以空白字符划分出各个字段
    if len(fields) != 5:
        return False
    # 分钟，小时，日，月份，星期
    minute, hour, dom, month, dow = fields
    dow_val = (dt.weekday() + 1) % 7        # Python Monday=0 → cron Sunday=0

    # 检查给定时间是否与 Cron 表达式的对应字段匹配
    m = _cron_field_matches(minute, dt.minute)
    h = _cron_field_matches(hour, dt.hour)
    dom_ok = _cron_field_matches(dom, dt.day)
    month_ok = _cron_field_matches(month, dt.month)
    dow_ok = _cron_field_matches(dow, dow_val)

    # 分钟，小时，月份必须全部匹配
    if not (m and h and month_ok):
        return False

    # DOM 和 DOW，即日和星期其中一个匹配即可
    dom_unconstrained = dom == "*"           # 日字段无约束（"*"表示任意）
    dow_unconstrained = dow == "*"           # 星期字段无约束
    if dom_unconstrained and dow_unconstrained:
        return True                          # 两者都没有限制
    if dom_unconstrained:
        return dow_ok                        # 仅由星期决定
    if dow_unconstrained:
        return dom_ok                        # 仅由日期决定
    return dom_ok and dow_ok                 # 两者都有限制，取 AND


# ---------- Cron 表达式验证 ----------
def _validate_cron_field(field: str, lo: int, hi: int) -> str | None:
    """验证 Cron 字段值是否在正确区间 [lo, hi] 内。"""
    if field == "*":
        return None
    if field.startswith("*/"):
        step_str = field[2:]
        if not step_str.isdigit():
            return f"Invalid step: {field}"
        step = int(step_str)
        if step <= 0:
            return f"Step must be > 0: {field}"
        return None
    if "," in field:
        for part in field.split(","):       # 多段匹配，验证每个子字段是否合法
            err = _validate_cron_field(part.strip(), lo, hi)
            if err:
                return err
        return None
    if "-" in field:
        parts = field.split("-", 1)
        # 范围匹配的两个边界都必须为数字
        if not parts[0].isdigit() or not parts[1].isdigit():
            return f"Invalid range: {field}"
        a, b = int(parts[0]), int(parts[1])
        if a < lo or a > hi or b < lo or b > hi:
            return f"Range {field} out of bounds [{lo}-{hi}]"
        if a > b:
            return f"Range start > end: {field}"
        return None
    if not field.isdigit():
        return f"Invalid field: {field}"
    val = int(field)
    if val < lo or val > hi:
        return f"Value {val} out of bounds [{lo}-{hi}]"
    return None


def validate_cron(cron_expr: str) -> str | None:
    """验证 Cron 表达式，返回错误信息或 None。"""
    fields = cron_expr.strip().split()
    if len(fields) != 5:
        return f"Expected 5 fields, but got {len(fields)}"
    bounds = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]
    names = ["minute", "hour", "day-of-month", "month", "day-of-week"]
    for i, (field, (lo, hi), name) in enumerate(zip(fields, bounds, names)):
        err = _validate_cron_field(field, lo, hi)
        if err:
            return f"{name}: {err}"
    return None


# ---------- 持久化 ----------
def save_durable_jobs():
    """持久化保存定时任务到磁盘。"""
    durable = [asdict(j) for j in scheduled_jobs.values() if j.duarable]
    DURABLE_PATH.write_text(json.dumps(durable, indent=2))


def load_durable_jobs():
    """从磁盘读取持久化的定时任务。"""
    if not DURABLE_PATH.exists():
        return
    try:
        jobs = json.loads(DURABLE_PATH.read_text())
        for j in jobs:
            job = CronJob(**j)
            err = validate_cron(job.cron)
            if err:
                safe_print(f"\033[31m> [cron] skipping invalid job {job.id}: {err}\033[0m")
                continue
            scheduled_jobs[job.id] = job
        valid = [j for j in jobs if j["id"] in scheduled_jobs]
        if valid:
            safe_print(f"\033[35m> [cron] loaded {len(valid)} durable job(s)\033[0m")
    except Exception:
        pass


# ---------- 任务注册/取消 ----------
def schedule_job(cron: str, prompt: str, recurring: bool = True,
                 durable: bool = True) -> CronJob | str:
    """注册一个新的定时任务。返回 CronJob 或错误字符串。"""
    err = validate_cron(cron)
    if err:
        return err
    job = CronJob(
        id=f"cron_{random.randint(0, 999999):06d}",
        cron=cron,
        prompt=prompt,
        recurring=recurring,
        duarable=durable
    )
    with cron_lock:
        scheduled_jobs[job.id] = job
    if durable:
        save_durable_jobs()
    safe_print(f"\033[35m> [cron register] {job.id} '{cron}' → {prompt[:40]}\033[0m")
    return job


def cancel_job(job_id: str) -> str:
    """取消一个定时任务。"""
    with cron_lock:
        job = scheduled_jobs.pop(job_id, None)
    if not job:
        return f"Job {job_id} not found"
    if job.duarable:
        save_durable_jobs()
    safe_print(f"\033[31m> [cron cancel] {job_id}\033[0m")
    return f"Cancelled {job_id}"


# ---------- 调度器线程 ----------
def cron_scheduler_loop():
    """守护线程：每秒检查一次，将匹配的定时任务加入待处理队列。"""
    while True:
        time.sleep(1)
        now = datetime.now()
        minute_marker = now.strftime("%Y-%m-%d %H:%M")
        with cron_lock:
            for job in list(scheduled_jobs.values()):
                try:
                    if cron_matches(job.cron, now):
                        if _last_fired.get(job.id) != minute_marker:
                            cron_queue.append(job)
                            _last_fired[job.id] = minute_marker
                            safe_print(f"\033[35m> [cron fire] {job.id} → "
                                  f"{job.prompt[:40]}\033[0m")
                            if not job.recurring:
                                scheduled_jobs.pop(job.id, None)
                                if job.duarable:
                                    save_durable_jobs()
                except Exception as e:
                    print(f"\033[31m> [cron error] {job.id}: {e}\033[0m")


def consume_cron_queue() -> list[CronJob]:
    """取出所有已触发的定时任务并清空队列。"""
    with cron_lock:
        fired = list(cron_queue)
        cron_queue.clear()
    return fired


def has_cron_queue() -> bool:
    """判断是否有待处理的定时任务。"""
    with cron_lock:
        return bool(cron_queue)


# ---------- 启动时初始化 ----------
load_durable_jobs()
threading.Thread(target=cron_scheduler_loop, daemon=True).start()
safe_print("\033[35m> [cron] scheduler thread started.\033[0m")


# ---------- Cron 工具包装（供 LLM 调用） ----------
def run_schedule_cron(cron: str, prompt: str,
                      recurring: bool = True, durable: bool = True) -> str:
    """LLM 工具：注册定时任务。"""
    result = schedule_job(cron, prompt, recurring, durable)
    if isinstance(result, str):
        return f"Error: {result}"
    return f"Scheduled {result.id}: '{cron}' -> {prompt}"


def run_list_crons(**kwargs) -> str:
    """LLM 工具：列出所有定时任务。kwargs 防御性接收 LLM 可能幻觉出的参数。"""
    with cron_lock:
        jobs = list(scheduled_jobs.values())
    if not jobs:
        return "No cron jobs. Use schedule_cron to add."
    lines = []
    for j in jobs:
        tag = "recurring" if j.recurring else "one-shot"
        dur = "durable" if j.duarable else "session"
        lines.append(
            f"{j.id}: '{j.cron}' -> {j.prompt[:40]}"
            f"[{tag}, {dur}]"
        )
    return "\n".join(lines)


def run_cancel_cron(job_id: str) -> str:
    """LLM 工具：取消定时任务。"""
    return cancel_job(job_id)
