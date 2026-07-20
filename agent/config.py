"""
Agent 配置模块：环境变量、常量、路径、API 客户端初始化。
"""

import json
import os
import re
import random
import subprocess
import time
import threading
from datetime import datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv
from openai import OpenAI

# macOS 的 libedit 在处理中文输入时有退格问题，这四行修复它
try:
    import readline
    readline.parse_and_bind("set bind-tty-special-chars off")
    readline.parse_and_bind("set input-meta on")
    readline.parse_and_bind("set output-meta on")
    readline.parse_and_bind("set convert-meta off")
except ImportError:
    pass

# 这行代码会自动寻找目录下的 .env 文件，并把里面的变量加载到系统的环境变量中
load_dotenv()

# ---------- 路径常量 ----------
WORKDIR = Path.cwd()                        # 获取当前工作目录
SKILLS_DIR = WORKDIR / "skills"             # skills 目录
# 工具调用结果持久化
TOOL_RESULTS_DIR = WORKDIR / ".task_outputs" / "tool-results"
TRANSCRIPT_DIR = WORKDIR / ".transcripts"
# 记忆存储目录与索引文件
MEMORY_DIR = WORKDIR / ".memory"
MEMORY_DIR.mkdir(exist_ok=True)
MEMORY_INDEX = MEMORY_DIR / "MEMORY.md"
# 任务持久化目录
TASKS_DIR = WORKDIR / ".task"
TASKS_DIR.mkdir(exist_ok=True)
# 定时任务持久化保存路径
DURABLE_PATH = WORKDIR / ".scheduled_tasks.json"

# ---------- 模型配置 ----------
PRIMARY_MODEL = "deepseek-v4-pro"
FALLBACK_MODEL = "deepseek-v4-flash"

# ---------- API 客户端 ----------
my_api_key = os.getenv("DEEPSEEK_API_KEY")
if not my_api_key:
    raise ValueError("找不到 API key！请检查 .env 配置文件")

client = OpenAI(
    api_key=my_api_key,
    base_url="https://api.deepseek.com"
)

# ---------- 全局状态 ----------
CURRENT_TODOS: list[dict] = []          # 所有任务当前的状态
SKILL_REGISTRY: dict[str, dict] = {}    # skill 注册表

# ---------- Token 与重试常量 ----------
ESCALATED_MAX_TOKENS = 64000            # 升级的上下文长度
DEFAULT_MAX_TOKENS = 16000              # 默认的上下文长度
MAX_RECOVERY_RETRIES = 3                # 输出被截断后的最大重试次数
MAX_RETRIES = 10                        # 网络波动的最大重试次数
BASE_DELAY_MS = 500                     # 基础延时间隔（毫秒）
MAX_CONSECUTIVE_529 = 3                 # 最大 529 错误连续发生次数
# 输出被截断后添加的提示词，让模型直接续写
CONTINUATION_PROMPT = (
    "Output token limit hit. Resume directly — "
    "no apology, no recap. Pick up mid-thought."
)

# ---------- 上下文压缩常量 ----------
CONTEXT_LIMIT = 50000
KEEP_RECENT = 3
PERSIST_THRESHOLD = 30000

# ---------- 记忆合并阈值 ----------
CONSOLIDATE_THRESHOLD = 10

# ---------- 全局锁 ----------
agent_lock = threading.Lock()

# ---------- 消息总线 ----------
# 文件邮箱
MAILBOX_DIR = WORKDIR / ".mailboxes"
MAILBOX_DIR.mkdir(exist_ok=True)

# ---------- 工作树 ----------
WORKTREES_DIR = WORKDIR / ".worktree"
WORKTREES_DIR.mkdir(exist_ok=True)
