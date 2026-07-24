# 06 — Cron 定时调度系统 (`cron.py`)

## 概述

`cron.py` 实现了**五段式 Cron 定时调度系统**，让 Agent 可以定时执行任务（如每日代码审查、定期依赖更新检查）。

## Cron 表达式

采用**标准五段式** Cron 格式：

```
分钟  小时  日  月  星期
 *     *    *   *   *       每分钟
 0     9    *   *   *       每天早上 9:00
 */5   *    *   *   *       每 5 分钟
 0     9    *   *   1-5     工作日早上 9:00
 0,30  *    *   *   *       每小时的第 0 和 30 分钟
```

## 核心数据结构

```python
@dataclass
class CronJob:
    id: str              # 任务 ID: cron_{random}
    cron: str            # Cron 表达式
    prompt: str          # 触发时注入的提示词
    recurring: bool      # True: 重复 | False: 一次性
    duarable: bool       # True: 持久化到磁盘
```

**全局状态**：
- `scheduled_jobs: dict[str, CronJob]` — 等待触发的所有任务
- `cron_queue: list[CronJob]` — 已触发、待处理的任务队列
- `cron_lock: threading.Lock()` — 线程安全锁
- `_last_fired: dict[str, str]` — 防重复触发（job_id → 上次触发时间）

## 字段匹配算法

### `_cron_field_matches(field, value)`

处理单个字段的匹配逻辑：

```python
def _cron_field_matches(field: str, value: int) -> bool:
    if field == "*":              # 通配：匹配任意值
        return True
    if field.startswith("*/"):    # 步进：*/5 → 每 5 分钟
        step = int(field[2:])
        return step > 0 and value % step == 0
    if "," in field:              # 枚举：0,15,30,45
        return any(_cron_field_matches(f.strip(), value) for f in field.split(","))
    if "-" in field:              # 范围：1-5
        low, high = field.split("-", 1)
        return int(low) <= value <= int(high)
    return value == int(field)    # 精确匹配
```

### `cron_matches(cron_expr, dt)` — 整体匹配

```python
def cron_matches(cron_expr: str, dt: datetime) -> bool:
    minute, hour, dom, month, dow = cron_expr.strip().split()
    
    m = _cron_field_matches(minute, dt.minute)
    h = _cron_field_matches(hour, dt.hour)
    dom_ok = _cron_field_matches(dom, dt.day)
    month_ok = _cron_field_matches(month, dt.month)
    dow_ok = _cron_field_matches(dow, dow_val)

    # 分钟、小时、月份必须全部匹配
    if not (m and h and month_ok):
        return False

    # DOM 和 DOW 的逻辑：两者都无约束 → 匹配
    # 一个有约束 → 由该约束决定
    # 两者都有约束 → 取 AND
    # 标准 Cron 语义：当 DOM 和 DOW 都受约束时，取 OR
```

**DOM 和 DOW 的特殊处理**：这是 Cron 表达式最易出错的点。标准语义是：
- 如果 DOM 和 DOW 都有限制，满足**其一**即可（OR 关系）
- 例：`0 0 15 * 1` 表示"每月 15 日 **或者** 每周一"

## 表达式验证

`validate_cron()` 对每个字段进行边界检查：

| 字段 | 范围 | 说明 |
|------|------|------|
| minute | 0-59 | |
| hour | 0-23 | |
| day-of-month | 1-31 | |
| month | 1-12 | |
| day-of-week | 0-6 | 0=Sunday |

支持的格式：`*`、`*/N`、`A,B,C`、`A-B`、`N`（精确值）。

## 持久化

```python
def save_durable_jobs():
    """持久化保存定时任务到磁盘。"""
    durable = [asdict(j) for j in scheduled_jobs.values() if j.duarable]
    DURABLE_PATH.write_text(json.dumps(durable, indent=2))

def load_durable_jobs():
    """从磁盘读取持久化的定时任务。"""
    # 加载时验证每个任务的 Cron 表达式
    # 无效表达式跳过并打印警告
```

- 只有 `duarable=True` 的任务才会持久化
- 启动时自动从 `.scheduled_tasks.json` 恢复
- 加载时会验证 Cron 表达式有效性（防止配置文件损坏）

## 调度线程

调度线程（在 `main.py` 中的 `queue_processor_loop`）的核心逻辑：

```python
def queue_processor_loop():
    while True:
        time.sleep(0.2)  # 200ms 检查间隔
        if not has_cron_queue():
            continue
        if not agent_lock.acquire(blocking=False):
            continue
        try:
            run_agent_turn_locked()
        finally:
            agent_lock.release()
```

**设计要点**：
- 200ms 轮询间隔，对 CPU 几乎零影响
- 非阻塞获取锁（`blocking=False`）：如果 Agent 正在处理用户请求，不等待
- **双重检查** `has_cron_queue()`：锁外和锁内各检查一次（防止竞态条件）

## 触发注入

当 Cron 任务触发时，提示词作为用户消息注入对话：

```python
fired = consume_cron_queue()
for job in fired:
    messages.append({"role": "user", "content": f"[Scheduled] {job.prompt}"})
```

**防重复**：使用 `_last_fired` 字典，job_id 映射到上次触发的分钟字符串，同分钟不重复触发。

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `main.py` | `queue_processor_loop` 守护线程轮询调度 |
| `agent_loop.py` | 每轮循环调用 `consume_cron_queue()` 注入已触发任务 |
| `tool_handlers.py` | 注册 `schedule_cron` / `list_crons` / `cancel_cron` 工具 |

## 设计要点

1. **内存 + 磁盘双重存储**：内存中快速匹配，磁盘上持久化恢复
2. **非抢占式调度**：不中断正在处理的 Agent Loop，等待空闲再执行
3. **防重复机制**：精确到分钟的去重，防止同分钟内多次触发
4. **启动验证**：加载持久化任务时重新验证 Cron 表达式，过滤无效任务
5. **一次性 vs 重复**：`recurring=False` 的任务触发后自动移除
