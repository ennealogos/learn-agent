import json, os, re, random, subprocess, yaml, time, threading
from openai import OpenAI
from datetime import datetime
from dotenv import load_dotenv
from pathlib import Path
from dataclasses import dataclass, asdict

try:
	import readline
	# macOS 的 libedit 在处理中文输入时有退格问题，这四行修复它
	readline.parse_and_bind("set bind-tty-special-chars off")
	readline.parse_and_bind("set input-meta on")
	readline.parse_and_bind("set output-meta on")
	readline.parse_and_bind("set convert-meta off")
except ImportError:
	pass

# 这行代码会自动寻找目录下的 .env 文件，并把里面的变量加载到系统的环境变量中
load_dotenv()
WORKDIR = Path.cwd() # 获取当前工作目录
SKILLS_DIR = WORKDIR / "skills" # skills目录
PRIMARY_MODEL = "deepseek-v4-pro"
FALLBACK_MODEL = "deepseek-v4-flash"
my_api_key = os.getenv("DEEPSEEK_API_KEY")
# 工具调用结果持久化
TOOL_RESULTS_DIR = WORKDIR / ".task_outputs" / "tool-results"
TRANSCRIPT_DIR = WORKDIR / ".transcripts"
# 记忆存储
MEMORY_DIR = WORKDIR / ".memory"; MEMORY_DIR.mkdir(exist_ok=True)
MEMORY_INDEX = MEMORY_DIR /"MEMORY.md"

# 所有任务当前的状态
CURRENT_TODOS: list[dict] = []
# skill注册表
SKILL_REGISTRY: dict[str, dict] = {}

ESCALATED_MAX_TOKENS = 64000 # 升级的上下文长度
DEFAULT_MAX_TOKENS = 16000 # 默认的上下文长度
MAX_RECOVERY_RETRIES = 3 # 输出被截断后的最大重试次数
MAX_RETRIES = 10 # 网络波动的最大重试次数、
BASE_DELAY_MS = 500 # 基础延时间隔
MAX_CONSECUTIVE_529 = 3 # 最大529错误连续发生错误次数
CONTINUATION_PROMPT = ( # 输出被截断后添加的提示词
    "Output token limit hit. Resume directly — "
    "no apology, no recap. Pick up mid-thought."
)
TASKS_DIR = WORKDIR / ".task"
TASKS_DIR.mkdir(exist_ok=True)

# 定时任务持久化保存路径
DURABLE_PATH = WORKDIR / ".scheduled_tasks.json"

if not my_api_key:
	raise ValueError("找不到 API key！请检查 .env 配置文件")

client = OpenAI(
	api_key=my_api_key,
	base_url="https://api.deepseek.com"
)
# --------- 定时调度器 ---------------
# Cron 表达式，五段式：
# 分钟  小时  日  月  星期
#  *    *    *   *   *      每分钟
#  0    9    *   *   *      每天早上 9:00
# */5   *    *   *   *      每 5 分钟
#  0    9    *   *  1-5     工作日早上 9:00


@dataclass
class CronJob:
	id: str
	cron: str	# "0 9 * * *" 设定的时间
	prompt: str	# 启动时需要注入的提示词
	recurring: bool	# True: 重复触发 False: 一次性触发
	duarable: bool	# True: 写入磁盘

scheduled_jobs: dict[str, CronJob] = {}	# 等待触发的任务
cron_queue: list[CronJob] = []	# 调度队列
cron_lock = threading.Lock()	# 调度队列锁
agent_lock = threading.Lock()	# agent 锁
_last_fired: dict[str, str] = {}	# job_id → "YYYY-MM-DD HH:MM"

def _cron_field_matches(field: str, value: int) -> bool:
	"""判断Cron字段是否与指定时间匹配"""
	# field：传入的 Cron 字段字符串，例如 "*/5"。
	# value：系统当前的真实时间值（例如，当前是第几分钟，范围是 0 到 59）。
	if field == "*":
		return True
	if field.startswith("*/"):	# 判断是否以 "*/" 开始，代表每（几分钟，几天等等）
		step = int(field[2:])	# 去除 "*/"
		return step > 0 and value % step == 0	# 判断当前时间是否到了指定模式的时间
	if "," in field: # 多值匹配 如：在分钟位写上 "0,15,30,45"，意思是：在第 0 分钟、或 15 分钟、或 30 分钟、或 45 分钟触发。
		return any(_cron_field_matches(f.strip(), value) for f in field.split(","))
	if "-" in field: # 如果分钟位写 "1-5" 代表1到5分钟触发
		low, high = field.split("-", 1)
		return int(low) <= value <= int(high)
	return value == int(field)

def cron_matches(cron_expr: str, dt: datetime) -> bool:
	"""检查一个五段式Cron表达式是否与给定时间匹配
	遵循标准 Cron 语义：当”日（DOM）“和”星期（DOW）“字段都受到约束时，两者采用逻辑或（OR）关系。"""
	field = cron_expr.strip().split()	# 以空白字符划分出各个字段
	if len(field) != 5:
		return False
	# 分钟，小时，日，月份，星期
	minute, hour, dom, month, dow = field
	dow_val = (dt.weekday() + 1) % 7	 # Python Monday=0 → cron Sunday=0

	# 检查给定时间是否与Cron表达式的对应字段匹配
	m = _cron_field_matches(minute, dt.minute)
	h = _cron_field_matches(hour, dt.hour)
	dom_ok = _cron_field_matches(dom, dt.day)
	month_ok = _cron_field_matches(month, dt.month)
	dow_ok = _cron_field_matches(dow, dow_val)

	# 分钟，小时，月份必须全部匹配
	if not (m and h and month_ok):
		return False
	# DOM 和 DOW，即日和星期其中一个匹配即可
	dom_unconstrained = dom == "*"
	dow_unconstrained = dow == "*"
	if dom_unconstrained and dow_unconstrained:
		# 两者都没有作限制（"*"表示任意）
		return True
	if dom_unconstrained:
		return dow_ok
	if dow_unconstrained:
		return dom_ok
	return dom_ok and dow_ok

def _validate_cron_field(field: str, lo: int, hi: int) -> str | None:
	"""验证Cron字段所指示的值是否在正确的区间内[lo, hi]"""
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
		for part in field.split(","): # 多段匹配，验证每个字段是否合法
			err = _validate_cron_field(part.strip(), lo, hi)
			if err: return err
		return None
	if "-" in field:
		parts = field.split("-", 1)
		if not parts[0].isdigit() or not parts[1].isdigit(): # 范围匹配的两个边界都必须位数字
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
	"""验证 Cron 表达式，返回错误信息或者 None"""
	fields = cron_expr.strip().split()
	if len(fields) != 5:
		return f"Excepted 5 fields, but got {len(fields)}"
	bounds = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]
	names = ["minute", "hour", "day-of-month", "month", "day-of-week"]
	for i, (field, (lo, hi), name) in enumerate(zip(fields, bounds, names)):
		err = _validate_cron_field(field, lo, hi)
		if err:
			return f"{name}: {err}"
	return None

def save_durable_jobs():
	"""持久化保存定时任务到磁盘的 .scheduled_tasks.json"""
	# durable 字段设置为True的任务转为字典
	durable = [asdict(j) for j in scheduled_jobs.values() if j.duarable]
	DURABLE_PATH.write_text(json.dumps(durable, indent=2)) # 将字典转为json字符串并保存

def load_durable_jobs():
	"""从磁盘读取持久化的定时任务"""
	if not DURABLE_PATH.exists():
		return
	try:
		jobs = json.loads(DURABLE_PATH.read_text())
		for j in jobs:
			job = CronJob(**j)
			err = validate_cron(job.cron) # 验证定时模式是否合法
			if err:
				print(f"\033[31m> [cron] skipping invalid job {job.id}: {err}\033[0m")
				continue
			scheduled_jobs[job.id] = job
		valid = [j for j in jobs if j["id"] in scheduled_jobs]
		if valid:
			print(f"\033[35m> [cron] loaded {len(valid)} durable job(s)\033[0m")
	except Exception:
		pass

def schedule_job(cron: str, prompt: str, recurring: bool = True,
				 durable: bool = True) -> CronJob | str:
	"""注册一个新的定时任务。返回 CronJob 或者 错误字符串"""
	err = validate_cron(cron)	# 验证提供的Cron表达式是否正确
	if err:
		return err
	job = CronJob(
		id = f"cron_{random.randint(0, 999999):06d}",
		cron = cron,
		recurring= recurring,
		duarable = durable
	)
	with cron_lock:
		scheduled_jobs[job.id] = job
	if durable:
		save_durable_jobs()
	print(f"\033[35m> [cron register] {job.id} '{cron}' → {prompt[:40]}\033[0m")
	return job

def cancel_job(job_id: str) -> str:
	"""取消一个定时任务"""
	with cron_lock:
		job = scheduled_jobs.pop(job_id, None)
	if not job:
		return f"Job {job_id} not found"
	if job.duarable:
		save_durable_jobs()
	print(f"\033[31m> [cron cancel] {job_id}\033[0m")
	return f"Cancelled {job_id}"

def cron_scheduler_loop():
	"""一个独立的守护线程
	每秒执行一轮，启动匹配的定时任务。
	每个任务发生的异常都会被单独捕获，以防止某个任务出错导致整个调度器线程终止。"""
	while True:
		time.sleep(1)
		now = datetime.now()	# 获取当前时间
		# 基于日期的执行标记，防止每日任务在第二天及之后被错误地跳过。
		minute_marker = now.strftime("%Y-%m-%d %H:%M")
		with cron_lock:
			for job in list(scheduled_jobs.values()):
				try:
					if cron_matches(job.cron, now):	# 当前时间匹配了该任务设定的模式
						# 该定时任务的上次执行日期标记与当前日期标记不同，添加到待执行的任务队列
						if _last_fired.get(job.id) != minute_marker:
							cron_queue.append(job)
							_last_fired[job.id] = minute_marker	# 更新标记
							print(f"\033[35m> [cron fire] {job.id} → "
								  f"{job.prompt[:40]}\033[0m")
							# 如果不是要求重复执行的任务, 将其移出任务列表
							if not job.recurring: 
								scheduled_jobs.pop(job.id, None)
								# 如果任务该任务是持久化任务，更新磁盘状态
								if job.duarable:
									save_durable_jobs()
				except Exception as e:
					print(f"\033[31m> [cron error] {job.id}: {e}\033[0m")

def consume_cron_queue() -> list[CronJob]:
	"""处理到时间的定时任务，将所有任务一次性全部取出"""
	with cron_lock:
		fired = list(cron_queue)	# 取出全部任务
		cron_queue.clear()	# 清空队列
	return fired

def has_cron_queue() -> bool:
	"""判断 cron_queue 队列中是否有等待被处理的任务"""
	with cron_lock:
		return bool(cron_queue)
	
# agent启动时就加载持久化的定时任务，并启动调度线程
load_durable_jobs()
threading.Thread(target=cron_scheduler_loop, daemon=True).start()
print("\033[35m> [cron] scheduler thread started.\033[0m")

# ------- Cron Tools ---------

def run_schedule_cron(cron: str, prompt: str,
					  recurring: bool = True, durable: bool = True) -> str:
	"""注册一个新的定时任务，并返回错误或注册成功的 CronJob"""
	result = schedule_job(cron, prompt, recurring, durable)
	if isinstance(result, str):
		return f"Error: {result}"
	return f"Scheduled {result.id}: '{cron}' -> {prompt}"

def run_list_crons() -> str:
	with cron_lock:
		jobs = list(scheduled_jobs.values()) # 取出所有的定时任务
	if not jobs :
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
	return cancel_job(job_id)


# --------- 持久化任务系统 ---------------
@dataclass # 数据容器装饰器
class Task:
	"""任务类：记录一个任务的基本信息与当前状态"""
	id: str # 任务id
	subject: str # 标题（主题）
	description: str # 任务描述
	status: str # pending | in_progress | completed
	owner: str | None # agent name (用于多agent场景)
	blockedBy: list[str] # 前置任务列表（本任务被列表中的任务阻塞，只有列表中的任务都完成了，本任务才可以开始）

def _task_path(task_id: str):
	"""返回指定任务的本地记录文件的路径"""
	return TASKS_DIR / f"{task_id}.json"

def save_task(task: Task):
	"""保存任务到磁盘"""
	_task_path(task.id).write_text(json.dumps(asdict(task), indent=2))

def check_cycle(target_task_id: str, proposed_blockedBy: list[str]) -> bool:
    """
    检查如果给 target_task_id 分配 proposed_blockedBy 依赖，是否会形成环。
    返回 True 表示有环，False 表示安全。
    """
    visiting = set() # 当前深度优先搜索路径上正在访问的节点
    visited = set()  # 已经彻底遍历过且确认无环的节点

    def dfs(current_id: str) -> bool:
        # 如果顺着依赖链往上找，又找到了我们要修改的目标任务，说明成环了！
        if current_id == target_task_id:
            return True
        # 如果遇到了当前路径上正在访问的节点，说明别的支线也存在环（防御性编程）
        if current_id in visiting:
            return True
        # 已经检查过的安全节点，直接跳过，节省性能
        if current_id in visited:
            return False

        visiting.add(current_id)
        
        # 加载当前节点的依赖
        if _task_path(current_id).exists():
            task = load_task(current_id)
            deps = task.blockedBy
        else:
            deps = [] # 依赖的任务文件不存在，自然没有更上游的依赖了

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

def create_task(subject: str, description: str = "", 
				blockedBy: list[str] | None = None) -> Task:
	"""创建一个任务，并自动保存于磁盘，返回创建的Task"""
	# 1. 先生成 ID
	task_id = f"task_{int(time.time())}_{random.randint(0, 9999):04d}"
	blockedBy = blockedBy or []
	# 2. 写入磁盘前，进行环检测
	if check_cycle(task_id, blockedBy):
		# 发现环！拦截并报错，绝不能存入磁盘
		raise ValueError(f"Task creation failed: "
				   f"Adding dependencies {blockedBy} creates a circular dependency (Cycle detected)!")
	# 3. 安全，正常创建于保存
	task = Task(
		id = f"{task_id}",
		subject=subject,
		description=description,
		status="pending",
		owner=None,
		blockedBy=blockedBy or []
	)
	save_task(task)
	return task

def load_task(task_id: str) -> Task:
	"""根据任务id从磁盘读取指定的任务文件"""
	return Task(**json.loads(_task_path(task_id).read_text()))

def list_tasks() -> list[Task]:
	"""扫描存储任务的文件夹，获取所有任务的基本信息和状态"""
	return [Task(**json.loads(p.read_text())) for p in sorted(TASKS_DIR.glob("task_*.json"))]

def get_task(task_id: str) -> str:
	"""以 json 字符串格式返回指定任务的所有内容"""
	task = load_task(task_id)
	return json.dumps(asdict(task), indent=2)

def can_start(task_id: str) -> bool:
	"""检查指定任务的前置任务是否都已经完成，找不到的依赖任务视作未完成（阻塞）"""
	task = load_task(task_id)
	for dependency_id in task.blockedBy:
		if not _task_path(dependency_id).exists():
			# 找不到存储该前置任务的文件，视作阻塞
			return False
		if load_task(dependency_id).status != "completed":
			return False # 前置任务存在但未完成
	return True

def claim_task(task_id: str, owner: str = "agent") -> str:
	"""任务认领，认领后，任务从pending变为in_progress，返回认领信息"""
	task = load_task(task_id)
	if task.status != "pending":
		return f"Task: {task_id} is {task.status}, can't claim!"
	if not can_start(task_id):
		# 依赖任务不存在或未完成
		deps = [d for d in task.blockedBy 
				if not _task_path(d).exists() or load_task(d).status != "completed"]
		return f"Blocked by: {deps}"
	# 认领任务并保存任务状态
	task.owner = owner
	task.status = "in_progress"
	save_task(task)
	print(f"\033[36m> [claim] {task.subject} -> in_progress (owner: {owner}\033[0m)")
	return f"Claimed {task.id} ({task.subject})"

def complete_task(task_id: str) -> str:
	"""推动任务状态机流转（完成任务），并触发依赖图的连锁反应（解锁下游）。"""
	task = load_task(task_id)
	if task.status != "in_progress": # 只有 in_progress 状态的任务才能完成
		return f"Task: {task.id} is {task.status}, can't complete."
	task.status = "completed"
	save_task(task)
	# 解锁下游任务（处于 "pending" 状态，且有前置依赖任务，且可以启动的任务）
	unblocked = [t.subject for t in list_tasks() 
				if t.status == "pending" and t.blockedBy and can_start(t.id)]
	print(f"\033[32m> [complete] {task.subject} ✓\033[0m")
	msg = f"Completed {task.id} ({task.subject})"
	if unblocked:
		msg += f"\nUnblocked: {','.join(unblocked)}"
		print(f"\033[33m> [unblocked] {', '.join(unblocked)}\033[0m")
	return msg # 返回给LLM的信息

# --------- 后台任务 ---------------

_bg_counter = 0
background_tasks: dict[str, dict] = {} # bg_id -> {too_call_id, command, status}
background_results: dict[str, str] = {} # bg_id -> output
background_lock = threading.Lock()

def is_slow_ooperation(tool_name: str, tool_input: dict) -> bool:
	"""回退启发式规则（主策略不可用时的备用方案）：可能花费30s以上的操作"""
	if tool_name != "bash":
		return False
	cmd = tool_input.get("command", "").lower()
	slow_keywords = ["install", "build", "test", "deploy", "compile",
					 "docker build", "pip install", "npm install",
					 "cargo build", "pytest", "make"]
	return any(kw in cmd for kw in slow_keywords)

def should_run_background(tool_name: str, tool_input: dict) -> bool:
	"""模型明确要求后台运行优先，否则使用回退作保底"""
	if tool_input.get("run_in_background"):
		return True
	return is_slow_ooperation(tool_name, tool_input)

def execute_tool(tool_call) -> str:
	"""执行工具并返回结果"""
	name = tool_call.function.name
	args = json.loads(tool_call.function.arguments)
	handler = TOOLHANDLERS.get(name)
	if handler:
		return handler(**args)
	print(f"Unknown tool: {name}")
	return f"Unknown tool: {name}"

def start_background_task(tool_call) -> str:
	"""在守护线程（主线程退出时，后台线程必须强制退出）中执行工具，返回后台线程id作工具调用占位"""
	global _bg_counter
	_bg_counter += 1
	bg_id = f"bg_{_bg_counter:04d}"

	name = tool_call.function.name
	args = json.loads(tool_call.function.arguments)
	cmd = args.get("command", name)

	def worker():
		result = execute_tool(tool_call)
		with background_lock:
			background_tasks[bg_id]["status"] = "completed"
			background_results[bg_id] = result

	with background_lock:
		background_tasks[bg_id] = {
			"tool_call_id": tool_call.id,
			"command": cmd,
			"status": "running"
		}
	thread = threading.Thread(target=worker, daemon=True)
	thread.start()
	print(f"\033[33m> [background] dispatched {bg_id}: {cmd[:40]}\033[0m")
	return bg_id

def collect_background_results() -> list[str]:
	"""以 task_notification 格式收集已完成的后台任务结果"""
	with background_lock:
		read_ids = [bg_id for bg_id, task in background_tasks.items()
					if task["status"] == "completed"]
	notifications = []
	for bg_id in read_ids:
		with background_lock:
			task = background_tasks.pop(bg_id)
			output = background_results.pop(bg_id, "")
		summary = output[:200] if len(output) > 200 else output
		notifications.append(
			f"<task_notification>\n"
			f"  <task_id>{bg_id}</task_id>\n"
			f"  <status>completed</status>\n"
			f"  <command>{task['command']}</command>\n"
			f"  <summary>{summary}</summary>\n"
			f"</task_notification>")
		print(f"\033[32m> [background done] {bg_id}: "
			  f"{task['command'][:40]} ({len(output)} chars)\033[0m")
		return notifications


# --------- 错误恢复相关 ---------------

class RecoveryState:
	"""在循环中跟踪错误恢复尝试"""
	def __init__(self):
		self.has_escalated = False
		self.truncated_recovery_count = 0 # 截断恢复次数
		self.consecutive_529 = 0
		self.has_attempted_reactive_compact = False
		self.current_model = PRIMARY_MODEL

def retry_delay(attempt, retry_after = None):
		"""采用带随机抖动的指数退避策略；若提供了 Retry-After，则优先遵循该值。"""
		if retry_after:
			return retry_after
		base = min(BASE_DELAY_MS * (2 ** attempt), 32000) / 1000
		jitter = random.uniform(0, base * 0.25)
		return base + jitter
	
def with_retry(fn , state: RecoveryState):
	"""对瞬时错误（429/529）采用指数退避重试；非瞬时错误则重新抛出，由外层处理程序处理。"""
	for attempt in range(MAX_RETRIES):
		try:
			result = fn()
			state.consecutive_529 = 0
			return result
		except Exception as e:
			name = type(e).__name__
			msg = str(e).lower()

			# 429 请求过多错误：指数退避
			if "ratelimit" in name.lower() or "429" in msg:
				delay = retry_delay(attempt)
				print(f"\033[33m> [429 rate limit] retry {attempt+1}/{MAX_RETRIES}"
		  			  f" wait {delay:.1f}s\033[0m")
				time.sleep(delay)
				continue

			# 529 服务过载: 指数退避 + 备用模型
			if "overloaded" in name.lower() or "529" in msg or "overloaded" in msg:
				state.consecutive_529 += 1
				if state.consecutive_529 >= MAX_CONSECUTIVE_529: # 超过了最大重试次数
					# 启用备用模型
					if FALLBACK_MODEL:
						state.current_model = FALLBACK_MODEL
						state.consecutive_529 = 0
						print(f"\033[31m> [529 x{MAX_CONSECUTIVE_529}]"
							  f" switching to {FALLBACK_MODEL}\033[0m")
					else:
						# 无备用模型
						state.consecutive_529 = 0
						print(f"\033[31m> [529 x{MAX_CONSECUTIVE_529}]"
                              f" no FALLBACK_MODEL_ID configured, continuing retry\033[0m")
				delay = retry_delay(attempt)
				print(f"\033[33m> [529 overloaded] retry {attempt+1}/{MAX_RETRIES},"
					  f" wait {delay:.1f}s\033[0m")
				time.sleep(delay)
				continue

			# 非瞬时错误（如 prompt-too-long、BadRequest 等）：立即抛出，交给 agent_loop 处理
			raise
	raise RuntimeError(f"Max retries ({MAX_RETRIES}) exceeded")

def is_prompt_too_long_error(e: Exception) -> bool:
	"""检查API错误是否为提示词超限"""
	msg = str(e).lower()
	return (("prompt" in msg and "long" in msg)
			or "prompt_is_too_long" in msg
			or "context_length_exceeded" in msg
			or "max_context_window" in msg
			or "maximum context length" in msg
			or ("context" in msg and "length" in msg and "exceed" in msg)
			or "too many token" in msg)

# --------- 提示词组装相关 ---------------

PROMPT_SECTIONS = {
	"identity": "You are a coding agent, Act, don't explain.",
	"tools": "Available tools: bash, read_file, write_file.",
	"workspace": f"Working directory: {WORKDIR}",
	"memory": "Relevant memories are injected below when available.",
}

# 动态组装系统提示词
def assemble_system_prompt(context: dict) -> str:
    """基于当前上下文状态，动态组装提示词"""
    sections = []
    
    # 必须读取的部分：identity, tools, workspace
    sections.append(PROMPT_SECTIONS["identity"])
    sections.append(PROMPT_SECTIONS["tools"])
    sections.append(PROMPT_SECTIONS["workspace"])
    
    # 选择性读取的部分 当前有记忆文件才添加
    memories = context.get("memories", "")
    if memories:
        sections.append(f"Relevant memories:\n{memories}")      
    
    return "\n\n".join(sections)
	
_last_context_key = None # 通过json.dumps 排序并转化为字符串的上下文状态
_last_prompt = None # 上一轮使用过的系统提示词

def get_system_prompt(context: dict) -> str:
	"""
	缓存包装器：只有在上下文状态发生变化时才重新组装
	"""
	global _last_context_key, _last_prompt
	# 使用当前上下文状态生成key
	key = json.dumps(context, sort_keys=True, ensure_ascii=False, default=str)
	# 确定当前上下文状态跟之前有没有发生变化
	if key == _last_context_key and _last_prompt:
		print("\033[90m> [cache hit] system prompt unchanged!\033[0m")
		return _last_prompt
	# 上下文状态发生了变化(新增了memories)
	_last_context_key = key
	_last_prompt = assemble_system_prompt(context)
	loaded = ["identity", "tools", "workspace"]
	if context.get("memories"):
		loaded.append("memories")
	print(f"\033[32m> [assembled] sections: {','.join(loaded)}\033[0m")
	return _last_prompt
	

def update_context(context: dict, messages: list) -> dict:
	"""更新当前系统的状态：有哪些工具，是否有记忆文件"""
	# 有memory文件才添加到context
	memories = ""
	if MEMORY_INDEX.exists():
		content = MEMORY_INDEX.read_text().strip()
		if content:
			memories = content
	return {
		"enabled_tools": list(TOOLHANDLERS.keys()),
        "workspace": str(WORKDIR),
		"memories": memories
    }


# ======================================================
#   工具调用函数

# 任务系统工具
def run_create_task(subject: str, description: str = "",
					blockedBy: list[str] | None = None) -> str:
	"""根据给定信息创建任务并返回任务创建信息给LLM"""
	task = create_task(subject, description, blockedBy)
	deps = f" (blocked by): {','.join(blockedBy)}" if blockedBy else ""
	print(f"\033[34m> [create] {task.subject}, [dependencies] {blockedBy}\033[0m")
	return f"Created {task.id}: [subject] {task.subject}, [dependencies] {blockedBy}"

def run_list_tasks() -> str:
	"""列出所有任务"""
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
	"""任务认领，认领后，任务从pending变为in_progress，返回认领信息"""
	try:
		return get_task(task_id)
	except FileExistsError:
		return f"Error: Task {task_id} not found!"
	
def run_claim_task(task_id: str) -> str:
	"""任务认领，认领后，任务从pending变为in_progress，返回认领信息"""
	return claim_task(task_id, owner = "agent")

def run_complete_task(task_id: str) -> str:
	"""推动任务状态机流转（完成任务），并触发依赖图的连锁反应（解锁下游）。"""
	return complete_task(task_id)


# 提取文件的元数据
def _parse_frontmatter(text: str) -> tuple[dict, str]: # (YAML元数据，正文)
	if not text.startswith("---"):
		return {}, text
	parts = text.split("---", 2) # 根据"---" 切分两次
	if len(parts) < 3:
		return {}, text
	try:
		meta = yaml.safe_load(parts[1]) or {}
	except yaml.YAMLError:
		meta = {}
	return meta, parts[2].strip()

def write_memory_file(name: str, mem_type: str, description: str, body: str):
	"""写入带 YAML 元数据的记忆文件"""
	# 合成正确的文件名
	slug = name.lower().replace(" ", "-").replace("/", "-")
	filename = f"{slug}.md"
	filepath = MEMORY_DIR / filename
	filepath.write_text(
		f"---\nname: {name}\ndescription: {description}\ntype: {mem_type}\n---\n\n{body}\n"
	)
	_rebuild_index()
	return filepath

def _rebuild_index():
	"""写入新记忆后，自动利用所有记忆文件重建 MEMORY.md 中的文件索引"""
	lines = []
	for f in sorted(MEMORY_DIR.glob("*.md")):
		if f.name == "MEMORY.md":
			continue # MEMORY.md 不需要加入索引
		raw = f.read_text()
		meta, body = _parse_frontmatter(raw)
		name = meta.get("name", f.stem) # f.stem: 获取不包含后缀的纯文件名
		description = meta.get("description", body.split("\n")[0][:80]) # 获取描述，如果没有则从正文第一行截取八十字作为描述
		# 每行格式为：- [文件名](带后缀的文件名) - 文件描述
		lines.append(f"- [{name}]({f.name}) - {description}")
	MEMORY_INDEX.write_text("\n".join(lines) + "\n" if lines else "")

def read_memory_index() -> str:
	"""在每轮对话前，读取 MEMORY.md 注入系统提示词"""
	if not MEMORY_INDEX.exists():
		return ""
	text = MEMORY_INDEX.read_text().strip()
	return text if text else ""

def read_memory_file(filename: str) -> str:
	"""根据给定文件名，读取对应的记忆文件的完整内容"""
	path = MEMORY_DIR / filename
	if not path.exists():
		return "Memory file do not exists."
	return path.read_text()

def list_memory_files() -> list[dict]:
	"""列出所有记忆文件的元数据"""
	result = []
	for f in sorted(MEMORY_DIR.glob("*.md")):
		if f.name == "MEMORY.md":
			continue
		raw = f.read_text()
		meta, body = _parse_frontmatter(raw)
		result.append({
			"filename": f.name,
			"name": meta.get("name", ""),
			"description": meta.get("description", ""),
			"type": meta.get("type", "user"),
			"body": body
		})
	return result

def select_relevant_memories(messages: list, max_items: int = 5) -> list[str]:
	"""通过将最近的对话与记忆的名称和描述进行匹配，以选择相关的记忆文件。
	该操作进行一次见的LLM调用，如果无法调用LLM，则给予记忆的名称和描述进行关键词匹配"""
	files = list_memory_files()
	if not files:
		return []
	recent_texts = []
	# 收集最近对话的高意图文本
	for msg in reversed(messages):
		role = msg.get("role", "")
		if role in ["user", "assistant"]:
			content = msg.get("content", "")
			if isinstance(content, str):
				clean_text = content.strip() # 防止空字符串占用位置s
				if clean_text:
					recent_texts.append(clean_text)
					if len(recent_texts) >= 3: # 收集三条就够了
						break
		else:
			continue
	
	# 反转为正确的顺序，并只截取前两千字符，保证核心意图不丢失
	recent = " ".join(reversed(recent_texts))[:2000]

	if not recent.strip(): # 列表为空
		return []
	
	# 构建记忆目录
	catalog_lines = [f"{i}: {f['name']} - {f['description']}" for i, f in enumerate(files)]
	catalog = "\n".join(catalog_lines)

	# 提示词
	prompt = (
		"Given the recent conversation and the memory catalog below, "
		"select the indices of memories that are clearly relevant. "
		"Return ONLY a JSON array of integers, e.g. [0, 3]. "
		"If none are relevant, return [].\n\n"
		f"Recent conversation:\n{recent}\n\n"
		f"Memory catalog:\n{catalog}"
	)
	try:
		response = client.chat.completions.create(
			model=PRIMARY_MODEL,
			messages=[{"role": "user", "content": prompt}],
			max_tokens=200
		)
		# 提取回答文本, 纯文本回答存在response.choices[0].message.conten中
		text = response.choices[0].message.content or "" 
		# 从回答中提取 JSON 数组
		match = re.search(r"\[.*?\]", text, re.DOTALL)
		if match: 
			indices = json.loads(match.group()) # 转为列表
			selected = []
			for idx in indices:
				if isinstance(idx, int) and 0 <= idx < len(files):
					selected.append(files[idx]["filename"]) # 将选中的文件名加入列表
					if len(selected) >= max_items:
						break
			return selected
	except Exception as e:
		pass

	# LLM 调用失败，转为关键字匹配
	keywords = [w.lower() for w in recent.split() if len(w) > 3]
	selected = []
	for f in files:
		text = (f["name"] + " " + f["description"]).lower()
		if any(kw in text for kw in keywords):
			selected.append(f["filename"])
			if len(selected) >= max_items:
				break
	return selected
	
def load_memories(messages: list) -> str:
	"""加载与最近对话相关的记忆并注入到上下文中"""
	selected_files = select_relevant_memories(messages)
	if not selected_files:
		return ""
	parts = ["<relevant_memories>"]
	for filename in selected_files:
		content = read_memory_file(filename)
		if content:
			parts.append(content)
		parts.append("</relevant_memories>")
	return "\n\n".join(parts)

def extract_memories(messages: list):
	"""从最近的对话中提取记忆，每一轮调用一次"""
	dialogue_parts = []
	# 提取最近的10条消息
	for msg in messages[-10:]:
		role = msg.get("role", "?")
		content = msg.get("content", "")
		if isinstance(content, str) and content.strip():
			dialogue_parts.append(f"{role}: {content}")
	dialogue = "\n".join(dialogue_parts)

	if not dialogue.strip(): # 如果提取到的消息为空，直接返回
		return
	# 检查已有的记忆，避免重复
	existing_memories = list_memory_files()
	existing_descrip = "\n".join(f"- {m['name']}: {m['description']}" for m in existing_memories) if existing_memories else "(none)"

	prompt = (
		"Extract user preferences, constraints, or project facts from this dialogue.\n"
		"Return a JSON array. Each item: {name, type, description, body}.\n"
		"- name: short kebab-case identifier (e.g. \"user-preference-tabs\")\n"
		"- type: one of \"user\" (user preference), \"feedback\" (guidance), "
		"\"project\" (project fact), \"reference\" (external pointer)\n"
		"- description: one-line summary for index lookup\n"
		"- body: full detail in markdown\n"
		"If nothing new or already covered by existing memories, return [].\n\n"
		f"Existing memories:\n{existing_descrip}\n\n"
		f"Dialogue:\n{dialogue[:4000]}"
	)

	# 调用LLM进行记忆总结
	try: 
		response = client.chat.completions.create(
			model=PRIMARY_MODEL,
			messages=[{"role": "user", "content": prompt}],
			max_tokens=800
		)
		# 提取回答文本
		text = response.choices[0].message.content

		match = re.search(r"\[.*\]", text, re.DOTALL)
		if not match:
			return
		items = json.loads(match.group())
		if not items:
			return
		count = 0
		for mem in items:
			name = mem.get("name", f"memory_{int(time.time())}")
			mem_type = mem.get("type", "user")
			description = mem.get("description", "")
			body = mem.get("body", "")
			if description and body:
				write_memory_file(name, mem_type, description, body)
				count += 1
		if count:
			print(f"\n\033[33m> [Memory: extracted {count} new memories.]\033[0m")
	except Exception:
		pass

# 记忆合并阈值
CONSOLIDATE_THRESHOLD = 10

def consolidate_memories():
	"""当记忆文件数量超过阈值时，合并重复或过时的记忆文件"""
	old_files = list_memory_files()
	if len(old_files) < CONSOLIDATE_THRESHOLD:
		return
	
	catalog = "\n\n".join(
		f"** {f['filename']}\nname: {f['name']}\ndescription: {f['description']}\ntype: {f['type']}\n{f['body']}"
		for f in old_files
	)

	prompt = (
		"Consolidate the following memory files. Rules:\n"
		"1. Merge duplicates into one\n"
		"2. Remove outdated/contradicted memories\n"
		"3. Keep the total under 30 memories\n"
		"4. Preserve important user preferences above all\n"
		"Return a JSON array. Each item: {name, type, description, body}.\n\n"
		f"{catalog[:16000]}"
	)
	try:
		response = client.chat.completions.create(
			model=PRIMARY_MODEL,
			messages={"role": "user", "content": prompt},
			max_tokens=3000
		)
		text = response.choices[0].message.content
		match = re.search(r"\[.*\]", text, re.DOTALL)
		if not match:
			return
		items = json.loads(match.group())

		# 删除旧记忆文件
		for f in MEMORY_DIR.glob("*.md"):
			if f.name != "MEMORY.md": # 保留MEMORY.md
				f.unlink() # 删除文件

		for mem in items:
			name = mem.get("name", f"memory_{int(time.time())}")
			descrip = mem.get("description", "")
			mem_type = mem.get("type", "")
			body = mem.get("body", "")
			if descrip and body:
				write_memory_file(name, mem_type, descrip, body)
		print(f"\033[33m> [Memory: consolidated {len(old_files) - len(items)} memories.]\033[0m")
	except Exception:
		pass

def _scan_skills():
	"""扫描skills，并将其元数据与内容存入内存"""
	if not SKILLS_DIR.exists():
		return
	for d in sorted(SKILLS_DIR.iterdir()):
		if not d.is_dir():
			continue
		manifest = d / "SKILL.md"
		if manifest.exists():
			raw = manifest.read_text()
			meta, body = _parse_frontmatter(raw)
			name = meta.get("name", d.name)
			description = meta.get("description", raw.split("\n")[0].lstrip("#").strip()) # 从meta中提取描述，如果不存在，就从原始数据中尝试提取第一行数据（去掉#和前后空格）
			SKILL_REGISTRY[name] = {"name": name, "description": description, "content": raw}

_scan_skills()

def list_skills() -> str:
	"""列出所有SKILLS"""
	if not SKILL_REGISTRY:
		return "(no skills found)"
	return "\n".join(f"-    **{skill['name']}: {skill['description']}** " for skill in SKILL_REGISTRY.values())

# subagent system prompt
SUB_SYSTEM = (
	f"You are a coding agent at {WORKDIR}. "
	"Complete the task you were given, then return a concise summary. "
	"Do not delegate further." # 别再分派了
)

# bash
def run_bash(command: str, **kwargs) -> str:
	"""Run bash command, kwargs 里面可能包含 {"run_in_background": True}，不用管它，直接执行原有逻辑"""
	dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]

	if any(d in command for d in dangerous):
		return "ERROR: dangerous command blocked!"
	
	try:
		result = subprocess.run(command, # 要执行的命令
								shell=True, # 传递给shell执行
								cwd=os.getcwd(), # 工作目录固定在当前工作目录执行
								capture_output=True, # 捕获输出，而不是输出到终端
								text=True, # 将输出自动解码为字符串
								timeout=120) # 防止卡死
		out = (result.stdout + result.stderr).strip()
		return out[:50000] if out else "(no output)" # 将输出返回
	except subprocess.TimeoutExpired:
		return "ERROR: timeout!"
	except (FileNotFoundError, OSError) as e:
		return f"ERROR: {e}"
	
def safe_path(p: str) -> Path:
	# 将工作目录路径与输入路径智能地拼接起来
	path = (WORKDIR / p).resolve() # 将拼接起来的的路径解析为绝对路径
	try:
		path.relative_to(WORKDIR) # 如果计算出来的目标路径不在工作目录下，则直接抛出异常
	except ValueError:
		raise ValueError(f"Path escape workspace: {p}")
	return path

# 读文件
# path: 读取文件的路径 limit: 读取的行数
def run_read(path: str, offset: int = 0,limit: int | None = None) -> str: # limit 可以不传值，默认为None，传入则必须为int
	try:
		# 读取安全路径指示的文件，并将其按 \n 切开组成一个列表
		lines = safe_path(path).read_text().splitlines() 
		total_lines = len(lines) # 总行数

		# 处理offset
		if offset and offset > 0:
			lines = lines[offset:]

		if limit and limit < len(lines):
			# 如果传入的行数合法，则按该行数截断并添加提示信息（剩余行数）
			lines = lines[:limit] 
			# 计算底部还剩下多少行没读完
			remaining = total_lines - (offset + limit)
			if remaining > 0:
				lines.append(f"... ({remaining} more lines)") 
		# 使用 "\n" 将列表中的行重新拼接为一个字符串
		return "\n".join(lines) 
	except Exception as e:
		return f"ERROR: {e}"

# 写文件
# path: 写入的文件路径 content: 需要写入的内容
def run_write(path: str, content: str) -> str:
	try:
		file_path = safe_path(path)
		file_path.parent.mkdir(parents=True, exist_ok=True) # 如果父目录们不存在就创建他们，存在就继续下一步
		file_path.write_text(content)
		return f"Write {len(content)} bytes to {path}."
	except Exception as e:
		return f"ERROR: {e}"

# 编辑路径制定文件的制定文件内容为新内容
# path: 要编辑的文件路径 old_text: 准备编辑的原始内容部分，new_text: 新的内容
def run_edit(path: str, old_text: str, new_text: str) -> str:
	try:
		file_path = safe_path(path)
		text = file_path.read_text() # 读取出文件中的所有内容通
		if old_text not in text: # 文件中没有准备编辑的部分
			return f"ERROR: text not found in {path}."
		file_path.write_text(text.replace(old_text, new_text))
		return f"Edited {path}"
	except Exception as e:
		return f"ERROR: {e}"

# 在工作文件夹搜索匹配指定模式的文件
# pattern: 要匹配的模式
def run_glob(pattern: str) -> str:
	import glob as g
	try:
		result = []
		for match in g.glob(pattern, root_dir=WORKDIR):
			if (WORKDIR / match).resolve().is_relative_to(WORKDIR): # 防止被符号链接等方式引导出工作目录
				result.append(match)
		return "\n".join(result) if result else "(no matches)" # 如果有匹配项，拼接为字符串
	except Exception as e:
		return f"ERROR: {e}"

def run_todo_write(todos: list) -> str:
	global CURRENT_TODOS
	# 使用大模型输出的任务状态（所有任务的状态）覆盖本地记录
	CURRENT_TODOS = todos
	lines = ["\n## Current Tasks"]
	for t in CURRENT_TODOS:
		icon = {"pending": "⏸️", "in_progress": "➡️", "completed": "✅"}[t["status"]] # 为t中的status匹配一个合适的图标
		lines.append(f" [{icon}]{t['content']}")

	print("\n".join(lines))
	return f"Updated {len(CURRENT_TODOS)} tasks."

# ================================================
# 四级上下文压缩管线

CONTEXT_LIMIT = 50000
KEEP_RECENT = 3
PERSIST_THRESHOLD = 30000

def estimate_size(msgs) -> int :
	"""估算上下文大小（字符数）"""
	return len(str(msgs))

def _message_has_tool_use(msg) -> bool:
	"""判断该消息是否为大模型发起的工具调用请求"""
	if msg.get("role") != "assistant":
		return False
	return bool(msg.get("tool_calls"))
	
def _is_tool_result_message(msg) -> bool:
	"""判断这条消息是否为回传给大模型的工具调用结果"""
	return isinstance(msg, dict) and msg.get("role") == "tool"

# L1: 如果message列表中的消息数量超出阈值，保留头部3条和尾部max_messages - 3条，裁剪中间消息
def snip_compact(messages, max_messages = 50):
	"""如果message列表中的消息数量超出阈值，保留头部3条和尾部max_messages - 3条，裁剪中间消息"""
	if len(messages) < max_messages:
		return messages
	keep_head , keep_tail = 3, max_messages - 3 # 保留的头尾消息数量'
	# 头部消息的结束标记和尾部消息的起始标记 (裁剪边界)
	head_end, tail_start = keep_head,len(messages) - keep_tail
	if head_end > 0 and _message_has_tool_use(messages[head_end-1]):
		# 如果要裁剪的边界是LLM的工具调用请求，那么下一条消息是工具调用结果，必须保证两者成对存在，而不是从中裁剪
		while head_end < max_messages and _is_tool_result_message(messages[head_end]):
			head_end += 1

	# 保证尾部裁剪边界也不会出现工具调用请求和工具调用结果被拆开
	if (tail_start > 0 and tail_start < len(messages)
		and _is_tool_result_message(messages[tail_start])
		and _message_has_tool_use(messages[tail_start - 1])
		):
		tail_start -= 1
	# 防御性判断：如果边界交叉，说明列表太短或全是连续工具调用，不进行裁剪
	if head_end > tail_start:
		return messages
	
	snipped = tail_start - head_end
	return messages[:head_end] + [{"role": "user", "content": f"snipped {snipped} messages"}] + messages[tail_start:]

def collect_tool_results(messages):
	"""收集所有工具执行结果"""
	tool_results = []
	for msg in messages:
		if isinstance(msg, dict) and msg.get("role") == "tool":
			tool_results.append(msg)
	return tool_results

# L2: 对旧的工具调用结果进行占位压缩
def micro_compact(messages):
	"""对旧的工具调用结果进行占位压缩"""
	tool_results = collect_tool_results(messages)
	# 如果工具调用总次数还未达到阈值，直接返回
	if len(tool_results) <= KEEP_RECENT:
		return messages
	# 只保留最近KEPP_RECENT个工具调用结果，其他的全部用占位消息进行压缩
	for msg in tool_results[:-KEEP_RECENT]:
		# Python 字典是引用传递，直接修改 msg["content"] 就会修改原 messages 列表里的数据
		content = msg.get("content", "")
		if isinstance(content, str) and len(content) > 120:
			msg["content"] = "[Earlier tool result compacted. Re-run if needed.]"
	
	return messages

# L3: 大输出落盘持久化
# 将大输出写入文件中，只保留<persisted-output>标记和前2000字符的预览
def persist_large_output(tool_call_id, output):
	"""将超大输出写入本地磁盘，只保留预览"""
	# 如果本次输出没用超过设定的阈值，直接返回
	if len(output) <= PERSIST_THRESHOLD:
		return output
	
	# 创建存放输出的文件夹（parents=True：如果目标目录的父级目录不存在，则递归创建所有中间目录， exist_ok=True：如果目标目录已经存在，不抛出异常，继续执行）
	TOOL_RESULTS_DIR.mkdir(parents=True, exist_ok=True)
	path = TOOL_RESULTS_DIR / f"{tool_call_id}.txt"
	if not path.exists(): 
		path.write_text(output)
	return f"<persisted-output>\nFull output: {path}\nPreview:\n{output[:2000]}\n</persisted-output>"

def tool_result_budget(messages, max_bytes = 2000):
	"""控制最新一轮工具回执的总大小，字符数超过阈值则落盘"""
	if not messages:
		return messages
	
	# 1. 收集【最新一轮】的连续工具回执
	# 从消息列表末尾开始向前遍历，遇到非 tool 消息（如 assistant 请求）即刻停止
	recent_tool_msgs = []
	for msg in reversed(messages):
		if isinstance(msg, dict) and msg.get("role") == "tool":
			recent_tool_msgs.append(msg)
		else:
			break
		
	# 定义一个辅助函数来计算这批消息的总字符数
	def get_total_size(msgs):
		return sum(len(str(msg.get("content", ""))) for msg in msgs)
	
	# 检查总大小是否超出阈值
	total_size = get_total_size(recent_tool_msgs)
	if total_size <= max_bytes:
		return messages
	
	# 超标则按照content长度降序排序（优先压缩最长的内容）
	ranked_content = sorted(recent_tool_msgs, key= lambda m: len(str(m.get("content", ""))), reverse=True)
	for msg in ranked_content:
		if total_size <= max_bytes:
			break
		content = str(msg.get("content", ""))
		if len(content) <= PERSIST_THRESHOLD:
			continue
		# 获取工具调用id
		tid = msg.get("tool_call_id", "unknown")
		# 执行持久化
		msg["content"] = persist_large_output(tid, content)
		# 重新计算工具输出的大小
		total_size = get_total_size(recent_tool_msgs)

	return messages

# L4: autoCompact: LLM全量摘要
def write_transcript(messages):
	"""将完整对话历史追加到json文件中"""
	TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
	path = TRANSCRIPT_DIR / f"transcript_{int(time.time())}.json"
	with path.open("w", encoding="utf-8") as f:
		for msg in messages:
			f.write(json.dumps(msg, default=str, ensure_ascii=False) + "\n")
	return path

import json

def summarize_history(messages):
	"""调用 LLM 对历史对话生成摘要"""

	# 优化：提取纯文本对话而非残缺 JSON，容错率更高，更省 Token
	dialogue_lines = []
	# 限制只取最近 50 条消息进行摘要，防止摘要本身超载
	for m in messages[-50:]:
		role = m.get("role", "unknown")
		# 限制单条消息长度，防止某条长代码刷屏
		content = str(m.get("content", ""))[:2000] 
		dialogue_lines.append(f"{role}: {content}")

	conversation = "\n".join(dialogue_lines)

	# 提示词结构保持不变，很优秀
	prompt = ("Summarize this coding-agent conversation so work can continue.\n"
			  "Preserve: 1. current goal, 2. key findings/decisions, 3. files read/changed, "
			  "4. remaining work, 5. user constraints.\nBe compact but concrete.\n\n" 
			  f"{conversation}")

	try:
		response = client.chat.completions.create(
			model=PRIMARY_MODEL,
			messages=[{"role": "user", "content": prompt}],
			max_tokens=8000
		)
		return response.choices[0].message.content.strip() or "(empty summary)"
	except Exception as e:
		print(f"\033[31m> [Summary Failed: {e}]\033[0m")
		return "(Summary generation failed due to API error.)"

def compact_history(messages):
	"""只做一件事：生成摘要，返回纯净的新历史"""
	if not messages: return []
	write_transcript(messages)
	summary = summarize_history(messages)

	return [{"role": "user", "content": f"[System Context: Conversation history has been compacted to save tokens.]\n\nSummary:\n{summary}"}]

# 紧急情况：API 还是返回 prompt_too_long（413），上下文增长速度快于压缩触发速度时
def reactive_compact(messages):
	"""响应式上下文压缩：当API抛出 prompt_too_long 错误时触发, 调用LLM进行上下文摘要"""
	transcript_path = write_transcript(messages)

	# 找出列表尾部最近的五条消息
	tail_start = max(0, len(messages) - 5)
	# 边界保护：确保不会将模型的工具调用请求和工具执行结果切分开
	if (tail_start > 0 and tail_start < len(messages)
		and _is_tool_result_message(messages[tail_start])
		and _message_has_tool_use(messages[tail_start - 1])):
		tail_start -= 1

	# 对前面的历史消息进行摘要
	summary = summarize_history(messages[:tail_start])

	# 将历史对话摘要与尾部的最新消息拼接在一起
	return [{"role": "user", "content": f"[Reactive compact]\n\n{summary}"}, *messages[tail_start:]]


def spawn_subagent(description: str, **kwargs) -> str:
	print(f"\n\033[35m> [Sub-agent spawned]\033[0m")
	messages = [
		{"role": "system", "content": SUB_SYSTEM},
		{"role": "user", "content": description}
		] # 定义一个干净的上下文，让其专注分配到的任务
	
	for _ in range(30):
		response = client.chat.completions.create(
			model=PRIMARY_MODEL,
			tools=SUB_TOOLS,
			messages=messages,
			max_tokens=DEFAULT_MAX_TOKENS,
		)
		# 2. 获取模型的回复对象
		response_msg = response.choices[0].message
		# 将其清洗为纯净的字典
		dict_response_msg = response_msg.model_dump(exclude_none=True)
		# 3. 将模型回复追加到请求中
		messages.append(dict_response_msg)
		if response.choices[0].finish_reason != "tool_calls":
			break

		for tool_call in response_msg.tool_calls:
			blocked_reason = trigger_hooks("PreToolUse", tool_call)
			if blocked_reason:
				messages.append({
					"role": "tool",
					"tool_call_id": tool_call.id,
					"content": blocked_reason
				})
				continue # 被屏蔽，跳过工具执行

			# 1) 解析参数
			args = json.loads(tool_call.function.arguments)
			# 2) 从分发表中获取要调用的工具函数
			handler = SUB_TOOLHANDLERS.get(tool_call.function.name)

			# 3) 执行工具
			if handler:
				output = handler(**args)
				# 工具执行后Hook
				trigger_hooks("PostToolUse", tool_call, output)
				print(f"\033[90m> [sub-agent] {tool_call.function.name}: {str(output)[:100]}\033[0m")

			else:
				# 防御机制：大模型有可能幻觉出一个不存在的工具，我们要把它接住
				output = f"[sub-agent] Error: Unknown tool \"{tool_call.function.name}\""
				print(f"\033[31m> [sub-agent] 未知工具: {tool_call.function.name}\033[0m")

				# 将工具的执行结果添加到请求中 (无论成功还是未知工具，都必须回传)
			messages.append({
				"role": "tool",
				"tool_call_id": tool_call.id,
				"content": str(output)
			})
			# 循环继续
	
	print(f"\033[35m> [Sub-agent done]\033[0m")
	# 返回总结
	return response_msg.content or "Sub-agent finished without final text."

def load_skill(name: str) -> str:
	"""根据提供的名称加载对应的SKILL内容"""
	skill = SKILL_REGISTRY.get(name)
	if not skill:
		return f"Skill: {name} not found!"
	return skill["content"]

# ======================================================

# ======================================================
#   工具分发
BASE_TOOLS = [
	{
	"type": "function", # 声明工具类型
	"function": { # 具体定义包裹在 function 字段中
		"name": "bash",
		"description": "Run a shell command.",
		"parameters": { # 定义该工具接收的参数格式 (JSON Schema规范)
			"type": "object", # 规定所有的参数要打包成一个 JSON 对象 (类似于 Python 字典)
			"properties": {  # 规定这个对象里面包含哪些具体的字段 
				"command": { # 字段名：command
					"type": "string", # 规定 command 必须是字符串
					"description": "The shell command to execute." # 对大模型解释这个字段的具体用途
				},
				"run_in_background": {
						"type": "boolean",
						"description": "Set to true for slow, long-running commands (e.g., npm install, pip install, build, make). This runs the command asynchronously, returning a background task ID immediately so you can proceed with other work. You will be notified when it finishes."
						}
			},
			"required": ["command"] # 必填项列表：强制模型在调用时必须提供 "command" 字段，不能省略
		}
	}
	},
	{
		"type": "function",
		"function": {
			"name": "read_file",
			"description": "Read file content.",
			"parameters": {
				"type": "object",
				"properties": {
					"path": {
						"type": "string",
						"description": "The path to the file to read."
					},
					"offset": {
						"type": "integer",
						"description": "The starting line offset."
					},
					"limit": {
						"type": "integer",
						"description": "The number of lines to read."
					}
				},
				"required": ["path"]
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "write_file",
			"description": "Write content to a file.",
			"parameters": {
				"type": "object",
				"properties": {
					"path": {
						"type": "string",
						"description": "The path to file to write."
					},
					"content": {
						"type": "string",
						"description": "The content to write."
					}
				},
				"required": ["path", "content"]
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "edit_file",
			"description": "Replace exact text in a file once.",
			"parameters": {
				"type": "object",
				"properties": {
					"path": {
						"type": "string",
						"description": "The file to edit."
					},
					"old_text": {
						"type": "string",
						"description": "The original part to edit."
					},
					"new_text": {
						"type": "string",
						"description": "The new content to replace the old_text."
					}
				},
				"required": ["path", "old_text", "new_text"]
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "glob",
			"description": "Find files match a glob pattern.",
			"parameters": {
				"type": "object",
				"properties": {
					"pattern": {
						"type": "string",
						"description": "The pattern to match."
					}
				},
				"required": ["pattern"]
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "todo_write",
			"description": "Create and manage a task list.",
			"parameters": {
				"type": "object",
				"properties": {
					"todos": {
						"type": "array",
						"description": "The full list of tasks to update.",
						"items": {
							"type": "object",
							"properties": {
								"content": {
									"type": "string"
								},
								"status": {
									"type": "string",
									"enum": ["pending", "in_progress", "completed"]
								}
							},
							"required": ["content", "status"]
						}
					}
				},
				"required": ["todos"]
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "load_skill",
			"description": "load the full content of skill.",
			"parameters": {
				"type": "object",
				"properties": {
					"name" : {
						"type": "string",
						"description": "The name of the skill to load."
					}    
				},
				"required": ["name"]
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "compact",
			"description": "Summarize earlier conversation to free context space.",
			"parameters": {
				"type": "object",
				"properties": {
					"focus": {
						"type": "string",
						"description": "Topics or key information that should be prioritized for preservation during history compaction."
					}
				},
				"required": ["focus"] 
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "schedule_cron",
			"description": "Schedule a cron job. cron is 5-field: min hour dom month dow.",
			"parameters": {
				"type": "object",
				"properties": {
					"cron": {
						"type": "string",
						"description": "5-field cron expression."
					},
					"prompt": {
						"type": "string",
						"description": "Message to inject when fired."
					},
					"recurring": {
						"type": "boolean",
						"description": "True=recurring, False=one-shot."
					},
					"durable": {
						"type": "boolean",
						"description": "True=persist to disk."
					}
				},
				"required": ["cron", "prompt"]
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "list_crons"
		}
	}

]

TOOLS = BASE_TOOLS + [
		{
		"type": "function",
		"function": {
			"name": "task",
			"description": "Launch a subagent to handle a complex subtask. Returns only the final conclusion.",
			"parameters": {
				"type": "object",
				"properties": {
					"description": {
						"type": "string",
						"description": "The prompt for subagent, descripting the task to do."
					},
					"run_in_background": {
                        "type": "boolean",
                        "description": "Set to true to delegate this subtask to a background worker. This allows you to immediately continue with other non-dependent tasks while the subagent works. You will be notified when the subagent finishes."
                    }
				},
				"required": ["description"]
			}
		}
	},
		{
		"type": "function",
		"function": {
			"name": "create_task",
			"description": "Create a new task with optional blockedBy dependencies.",
			"parameters": {
				"type": "object",
				"properties": {
					"subject": {
						"type": "string",
						"description": "The subject of this task."
					},
					"description": {
						"type": "string",
						"description": "The detail work for this task."
					},
					"blockedBy": {
						"type": "array",
						"description": "The tasks need to complete before starting this task.",
						"items": {
							"type": "string",
							"description": "The task id of dependency task."
						}
					}
				},
				"required": ["subject"]
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "list_tasks",
			"description": "List all tasks with status, owner, and dependencies.",
			"parameters": {
				"type": "object",
				"properties": {},
				"required": []
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "get_task",
			"description": "Get full details of a specific task by ID.",
			"parameters": {
				"type": "object",
				"properties": {
					"task_id": {
						"type": "string",
						"description": "The id of task to get."
					}
				},
				"required": ["task_id"]
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "claim_task",
			"description": "Claim a pending task. Sets owner, changes status to in_progress.",
			"parameters": {
				"type": "object",
				"properties": {
					"task_id": {
						"type": "string",
						"description": "The id of task to claim."
					}
				},
				"required": ["task_id"]
			}
		}
	},
	{
		"type": "function",
		"function": {
			"name": "complete_task",
			"description": "Complete an in-progress task. Reports unblocked downstream tasks.",
			"parameters": {
				"type": "object",
				"properties": {
					"task_id": {
						"type": "string",
						"description": "The id of task to complete."
					}
				},
				"required": ["task_id"]
			}
		}
	}
]


BASE_TOOLHANDLERS = {
	"bash": run_bash,
	"read_file": run_read,
	"write_file": run_write,
	"edit_file": run_edit,
	"glob": run_glob,
	"todo_write": run_todo_write,
	"load_skill": load_skill,
	"compact": compact_history
}

TOOLHANDLERS = BASE_TOOLHANDLERS | {
	"task": spawn_subagent,
	"create_task": run_create_task,
	"list_tasks": run_list_tasks,
	"get_task": run_get_task,
	"claim_task": run_claim_task,
	"complete_task": run_complete_task
}

# 提取出纯粹的执行层工具
WORKER_TOOLS_NAMES = ["bash", "read_file", "write_file", "edit_file", "glob", "todo_write", "load_skill", "compact"]

SUB_TOOLS = [tool for tool in BASE_TOOLS if tool["function"]["name"] in WORKER_TOOLS_NAMES]
SUB_TOOLHANDLERS = {k: v for k, v in BASE_TOOLHANDLERS.items() if k in WORKER_TOOLS_NAMES}

# ======================================================
#   执行前的权限检查：拒绝列表 -> 规则匹配 -> 用户审批
# 1. 硬拒绝列表
DENY_LIST = [
	"rm -rf /", "sudo", "shutdown", "reboot",
	"mkfs", "dd if=", "> /dev/sda",
]
 
def check_deny_list(command: str) -> str | None:
	for pattern in DENY_LIST:
		if pattern in command:
			return f"Blocked: \"{pattern}\" is on the deny list."
	return None

# 2. 规则匹配
# 描述什么时候需要询问用户，每条规则制定工具与检查条件
PERMISSION_RULES = [
	{
		"tools": ["write_file", "edit_file"],
		"check": lambda args: not (WORKDIR / args.get("path", "")).resolve().is_relative_to(WORKDIR),
		"message": "Writing outside workspace."
	},
	{
		"tools": ["bash"],
		"check": lambda args: any(kw in args.get("command", "") for kw in ["rm ", "> /etc/", "chmod 777"]),
		"message": "Potentially destructive command."
	}
]

def check_rules(tool_name: str, args: dict) -> str | None:
	for rule in PERMISSION_RULES:
		if tool_name in rule["tools"] and rule["check"](args):
			return rule["message"]
	return None

# 3. 规则命中后，暂停等待用户确认
def ask_user(tool_name: str, args: dict, reason: str) -> str:
	print(f"\n ⚠️ {reason}")
	print(f"    Tool: {tool_name}({args})")
	choice = input("    Allow? (Y/N) ").strip().lower()
	return "allow" if choice in ("y","yes") else "deny"

# 将三道闸门串在一起
def permission_hook(tool_call) -> str | None:
	# 硬拒绝
	args = json.loads(tool_call.function.arguments)
	if tool_call.function.name == "bash":
		reason = check_deny_list(args.get("command", ""))
		if reason:
			print(f"\n ⛔️ {reason}")
			return reason
		
	# 规则匹配 -> 用户审批
	reason = check_rules(tool_call.function.name, args)
	if reason:
		decision = ask_user(tool_call.function.name, args, reason)
		if decision == "deny":
			print("Permission denied by user.")
			return "Permission denied by user."
		
	return None

# hook注册
HOOKS = {
	"UserPromptSubmit": [], # 用户提交提示词之后，进入LLM之前（典型用途：输入验证，注入上下文）
	"PreToolUse": [], # 工具执行之前（权限检查，日志记录）
	"PostToolUse": [], # 工具调用之后（输出检查、副作用（自动git add等））
	"Stop": [] # 循环即将退出时（收尾清理）
}

def register_hook(event: str, callback):
	HOOKS[event].append(callback)

def trigger_hooks(event: str, *args):
	for call_back in HOOKS[event]:
		output = call_back(*args)
		if output is not None:
			return output
		
	return None

# UserPromptSubmit 
# 只进行日志演示
def context_inject_hook(query: str) -> str | None:
	"""Inject current working directory info into every prompt."""
	print(f"\033[90m> [HOOK]   UserPromptSubmit: working in {WORKDIR}\033[0m")
	return None # return None = no modification, let prompt through

# 日志记录hook
def log_hook(tool_call):
	args = json.loads(tool_call.function.arguments)
	print(f"[HOOK]  ")
	# 根据工具类型，只打印最关键的参数
	if tool_call.function.name == "bash":
		print(f"\033[33m> bash$ {args.get('command')}\033[0m")
	elif tool_call.function.name == "read_file":
		limit_info = f" (limit={args.get('limit')})" if args.get("limit") else ""
		print(f"\033[33m> read_file: {args.get('path')}{limit_info}\033[0m")
	elif tool_call.function.name == "write_file":
		print(f"\033[33m> write_file: {args.get('path')}\033[0m")
	elif tool_call.function.name == "edit_file":
		print(f"\033[33m> edit_file: {args.get('path')}\033[0m")
	elif tool_call.function.name == "glob":
		print(f"\033[33m> glob: {args.get('pattern')}\033[0m")
	else:
		print(f"\033[33m> {tool_call.function.name}({args})\033[0m")

def large_output_hook(tool_call, output):
	if len(str(output)) > 100000:
		print(f"[HOOK]  ⚠️ Large output from {tool_call.function.name}.")

def summary_hook(messages: list) -> str | None:
	"""Print a summary when the loop is about to stop."""
	# 直接统计 messages 列表中，类型是字典且 role 为 tool 的元素个数
	tool_count = sum(1 for m in messages if isinstance(m, dict) and m.get("role") == "tool")
	
	print(f"\033[90m> [HOOK] Stop: session used {tool_count} tool calls\033[0m")
	return None   # return None = allow stop, return string = force continuation

register_hook("UserPromptSubmit", context_inject_hook)
register_hook("PreToolUse", permission_hook)
register_hook("PreToolUse", log_hook)
register_hook("PostToolUse", large_output_hook)
register_hook("Stop", summary_hook)



# ================================================

rounds_since_todo = 0
MAX_REACTIVE_RETRIES = 1  # 响应式上下文压缩的最大重试次数

def agent_loop(messages, context):
	"""
	主循环：
	+----------+      +-------+      +---------+
	|   User   | ---> |  LLM  | ---> |  Tool   |
	|  prompt  |      |       |      | execute |
	+----------+      +---+---+      +----+----+
						  ^               |
						  |   tool_result |
						  +---------------+
						  (loop continues)
	将工具执行结果追加到message中，再次输入给LLM
	"""
	global rounds_since_todo
	# 为当前轮对话注入相关记忆
	memories_content = load_memories(messages)
	# 找到最新一条消息
	memory_turn = len(messages) - 1 if messages and isinstance(messages[-1].get("content"), str) else None
	# 构建系统提示词
	system = get_system_prompt(context)
	state = RecoveryState()
	max_tokens = DEFAULT_MAX_TOKENS
	while (True):
		# 在进行上下文压缩钱，保存当前消息列表的快照，以便后续的记忆提取
		messages_snap_shot = [dict(m) for m in messages]
		# L3: 大输出持久化 触发条件：最新一轮的工具调用结果（可能是连续消息）的字符数超过阈值
		messages[:] = tool_result_budget(messages)
		# L1: 压缩中间上下文 触发条件：消息列表 messages 中的消息数量超过阈值，保留头部3条尾部47条消息，裁剪中间消息（保证裁剪边界不会将工具调用与调用结果拆开）
		messages[:] = snip_compact(messages)
		# L2: 对旧的工具执行结果进行占位压缩 触发条件：只要消息列表中的工具调用结果超过阈值 KEEP_RECENT ，就只保留最新 KEEP_RECENT 其余的全部用占位消息替代
		messages[:] = micro_compact(messages)
		# L4: 消息总长度还是超过阈值，触发LLM摘要
		if estimate_size(messages) > CONTEXT_LIMIT:
			print("[auto compact]")
			messages[:] = compact_history(messages)

		# 增加Nag reminder，模型连续三轮没调用todo_write，自动注入一条提醒
		if rounds_since_todo >= 3 and messages:
			messages.append({
				"role": "user",
				"content": "<reminder>Update your todos.</reminder>"
			})
			rounds_since_todo = 0

		try:
			request_messages = [dict(m) for m in messages]
			# 保证本轮注入的记忆不会留在历史消息列表中污染消息上下文
			if memories_content and memory_turn is not None and memory_turn < len(messages):
				request_messages[memory_turn] = {
					**messages[memory_turn],
					"content": memories_content + "\n\n" + messages[memory_turn]["content"]
				}
			# 无论前面有没有注入记忆，把 System 塞在最开头
			request_messages.insert(0, {"role": "system", "content": system})
			# 1. 调用LLM
			response = with_retry(
				lambda mt = max_tokens, mdl = state.current_model:
				client.chat.completions.create(
					model=mdl,
					messages=request_messages,
					tools=TOOLS,
					max_tokens=mt
				),
				state=state
			)
		except Exception as e :
			# 提示词超出限制 -> 响应式上下文压缩
			if is_prompt_too_long_error(e):
				if not state.has_attempted_reactive_compact: # 先尝试压缩
					messages[:] = reactive_compact(messages)
					state.has_attempted_reactive_compact = True
					continue
				# 已经尝试过压缩了，再次压缩无意义
				print("\033[31m> [unrecoverable] still too long after compact\033[0m")
				messages.append({"role": "assistant", "content": "[Error] Context too large, cannot continue."})
				return
			# 无法恢复的错误
			name = type(e).__name__
			print(f"\033[31m> [unrecoverable] {name}: {str(e)[:100]}\033[0m")
			messages.append({"role": "assistant", "content": f"[Error] {name}: {str(e)[:200]}"})
			return
		
		# 输出token达到限制
		finish_reason = response.choices[0].finish_reason
		if finish_reason == "length":
			if not state.has_escalated: # 如果还没有启用升级的输出token限制，升级输出并重试
				state.has_escalated = True
				max_tokens = ESCALATED_MAX_TOKENS
				print(f"\033[33m> [max_tokens] escalating"
					f" {DEFAULT_MAX_TOKENS} -> {ESCALATED_MAX_TOKENS}\033[0m")
				continue
			# 已经启用了升级的输出限制，但依然碰到输出被截断的错误，只能保存已经输出的内容，让模型继续输出
			truncated_message = response.choices[0].message.model_dump(exclude_none=True)
			messages.append(truncated_message)
			if state.truncated_recovery_count < MAX_RECOVERY_RETRIES: # 续写次数最大为3
				messages.append({"role": "user", "content": CONTINUATION_PROMPT})
				state.truncated_recovery_count += 1
				print(f"\033[33m> [max_tokens] continuation"
					  f" {state.truncated_recovery_count}/{MAX_RECOVERY_RETRIES}\033[0m")
				continue
			print("\033[31m> [max_tokens] recovery limit reached\033[0m")
			return
		
		# 2. 获取模型的回复对象
		response_msg = response.choices[0].message
		# 将其清洗为纯净的字典
		dict_response_msg = response_msg.model_dump(exclude_none=True)
		# 3. 将模型回复追加到请求中
		messages.append(dict_response_msg)

		# 4. 终止信号检查：如果不是要求调用工具，说明任务完成，退出循环 
		# (问题：当后台任务还在处理，但agent没有再调用工具，会直接退出)
		if (response.choices[0].finish_reason != "tool_calls"):
			force = trigger_hooks("Stop", messages)
			if force:
				messages.append({"role": "user", "content": force})
				continue
			# 检查是否有还在跑的后台任务
			if background_tasks:
				print("\033[36m> [Agent Waiting] 存在运行中的后台任务，等待中...\033[0m")
				time.sleep(3) # 轮询间隔，避免疯狂空转吃满 CPU
				# 尝试收集结果
				bg_notifications = collect_background_results()
				if bg_notifications:
					messages.append({
						"role": "user",
						"content": "System Notification: Background task completed!\n" + "\n".join(bg_notifications)
					})
					continue # 拿到结果了，进入下一轮循环，LLM 被重新唤醒
				else:
					# 还没跑完，可以制造一条空消息，或者告诉大模型继续等
					# 最省 Token 的做法是不发新消息，直接 continue，它会带着刚才的上下文再思考一次
					# 或者显式注入一条等待提示
					messages.append({
						"role": "user",
						"content": "System Notification: Background tasks are still running. Please continue to wait."
					})
					continue
			# 使用保存的快照提取记忆
			extract_memories(messages_snap_shot)
			# 如果记忆文件超过阈值合并重复和过时的项
			consolidate_memories()
			return

		rounds_since_todo +=1
		# 5. 模型要求调用工具
		for tool_call in response_msg.tool_calls:
			# LLM 要求调用 compact 时，触发 compact_history
			if tool_call.function.name == "compact":
				messages[:] = compact_history(messages)
				messages.append({"role": "user", "content": "Compacted. Conversation history has been summarized."})
				break # 结束这轮调用，根据压缩后的上下文重新开始

			# 工具执行前的Hook
			blocked_reason = trigger_hooks("PreToolUse", tool_call)
			if blocked_reason:
				messages.append({
					"role": "tool",
					"tool_call_id": tool_call.id,
					"content": blocked_reason
				})
				continue # 被屏蔽，跳过工具执行
			# 1) 解析参数
			args = json.loads(tool_call.function.arguments)
			# 检查是否需要转为后台执行
			if should_run_background(tool_call.function.name, args):
				bg_id = start_background_task(tool_call)
				messages.append({
					"role": "tool",
					"tool_call_id": tool_call.id,
					"content":  f"[Bcakground task {bg_id} started] "
								f"Command: {args.get('command', '')}."
								f"Result will be available when complete."})
			else:
				output = execute_tool(tool_call)
				# 工具执行后Hook
				trigger_hooks("PostToolUse", tool_call, output)
				print(str(output)[:200]) # 输出部分内容
				if tool_call.function.name == "todo_write":
					rounds_since_todo = 0
				# 将工具的执行结果添加到请求中 (无论成功还是未知工具，都必须回传)
				messages.append({
					"role": "tool",
					"tool_call_id": tool_call.id,
					"content": str(output)
				})
		# 每轮查看后台任务是否完成
		bg_notifications = collect_background_results()
		if bg_notifications:
			messages.append({
				"role": "user",
				"content": "System Notification: Background task completed!\n" + "\n".join(bg_notifications)
			})

		# 每轮从新评估上下文状态
		context = update_context(context, messages)
		system = get_system_prompt(context)
		# 循环继续，deepseek 就能看到工具调用的输出了

if __name__ == "__main__":
	print("Agent Start!")
	print("输入问题，回车发送。输入 q 退出。\n")
	context = update_context({},[])
	history = []
	while True:
		try:
			query = input("\033[36m Agent (input) >> \033[0m")
			trigger_hooks("UserPromptSubmit", query) # 进入LLM之前，触发hook
		except (EOFError, KeyboardInterrupt):
			break
		if query.strip().lower() in ("q", "exit", ""): # 退出agent
			break
		# 1. 将用户的提问加入历史
		history.append({"role": "user", "content": query})
		# 2. 启动核心循环
		agent_loop(history, context)
		context = update_context(context, history)
		# 3. 打印最终的文本回复
		final_message = history[-1]
		if final_message.get("content"):
			print(final_message.get("content"))
			
		print()

	print("Bye!")