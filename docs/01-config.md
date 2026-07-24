# 01 — 配置模块 (`config.py`)

## 概述

`config.py` 是 AIAgent 的**全局配置中心**，负责：
- 环境变量加载与 API 客户端初始化
- 工作目录下的路径常量定义
- 模型参数与阈值配置
- 中文输入兼容性修复（macOS libedit）

## 核心配置

### API 客户端初始化

```python
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()  # 自动加载 .env 文件

my_api_key = os.getenv("DEEPSEEK_API_KEY")
if not my_api_key:
    raise ValueError("找不到 API key！请检查 .env 配置文件")

client = OpenAI(
    api_key=my_api_key,
    base_url="https://api.deepseek.com"
)
```

**关键点**：
- 使用 `python-dotenv` 自动加载 `.env` 文件
- API Key 缺失时，**启动即抛异常**（fail-fast 原则），而非在 API 调用时才发现
- 使用兼容 OpenAI SDK 的 DeepSeek API

### 模型配置

```python
PRIMARY_MODEL = "deepseek-v4-pro"       # 主力模型（强推理）
FALLBACK_MODEL = "deepseek-v4-flash"    # 备用模型（低延迟，529 过载时切换）
```

**设计意图**：当主力模型持续返回 529（服务过载）错误时，自动切换到备用模型，避免服务中断。

### 路径常量

```python
WORKDIR = Path.cwd()                          # 当前工作目录
SKILLS_DIR = WORKDIR / "skills"               # 技能定义目录
TOOL_RESULTS_DIR = WORKDIR / ".task_outputs" / "tool-results"  # 工具输出持久化
TRANSCRIPT_DIR = WORKDIR / ".transcripts"      # 对话转录存档
MEMORY_DIR = WORKDIR / ".memory"              # 记忆存储
MEMORY_INDEX = MEMORY_DIR / "MEMORY.md"       # 记忆索引文件
TASKS_DIR = WORKDIR / ".task"                 # 任务持久化
DURABLE_PATH = WORKDIR / ".scheduled_tasks.json"  # Cron 持久化
```

**设计意图**：所有持久化数据统一存放在隐藏目录中（`.` 前缀），保持工作目录整洁。

### 上下文阈值

| 常量 | 默认值 | 用途 |
|------|--------|------|
| `CONTEXT_LIMIT` | 上下文大小上限 | 触发 L4 压缩 |
| `KEEP_RECENT` | 保留最近的工具结果数 | L2 压缩策略 |
| `PERSIST_THRESHOLD` | 输出落盘阈值 | L3 压缩策略 |
| `MAX_RECOVERY_RETRIES` | 最大恢复重试次数 | 输出截断恢复 |
| `MAX_RETRIES` | 最大重试次数 | API 调用重试 |
| `BASE_DELAY_MS` | 基础延迟 (ms) | 指数退避起点 |
| `MAX_CONSECUTIVE_529` | 连续 529 阈值 | 触发模型切换 |

### 线程锁

```python
agent_lock = threading.Lock()
```

**全局互斥锁**：保证同一时刻只有一个 Agent Loop 在执行。这是系统的核心并发控制机制。

### macOS 中文输入修复

```python
try:
    import readline
    readline.parse_and_bind("set bind-tty-special-chars off")
    readline.parse_and_bind("set input-meta on")
    readline.parse_and_bind("set output-meta on")
    readline.parse_and_bind("set convert-meta off")
except ImportError:
    pass
```

macOS 的 `libedit` 在处理中文输入时有退格问题，这四行配置修复了它，使得在 macOS 终端中可以正常使用中文输入。

## 依赖关系

- **被几乎所有模块导入**：提供 `client`、`WORKDIR`、`PRIMARY_MODEL` 等全局常量
- **导入 `python-dotenv`**：自动管理环境变量
- **导入 `openai`**：LLM API 调用
- **导入 `yaml`**：YAML 解析（记忆系统的 Frontmatter）

## 设计要点

1. **Fail-fast**：API Key 缺失时启动即报错，避免运行时才发现配置问题
2. **集中管理**：所有路径、阈值、模型名集中定义，避免魔法数字
3. **平台兼容**：针对 macOS 的特殊处理用 `try/except` 包裹，不影响其他平台
4. **不依赖其他模块**：`config.py` 是纯粹的配置提供者，不导入项目内其他模块
