# AI Agent — 多模态编码助手

基于 LLM 的 AI 编码助手，从零构建的 Agent 系统。支持工具调用、任务管理、团队协作、工作隔离和外部工具接入。

## 特性

- **基础工具**：bash、文件读写、glob 搜索、todo 管理
- **任务系统**：任务 CRUD、依赖图环检测、状态机流转
- **上下文压缩**：四级管线（L1 裁剪 → L2 占位 → L3 落盘 → L4 LLM 摘要）
- **记忆系统**：YAML 元数据、LLM 检索、自动提取、去重合并
- **错误恢复**：指数退避重试、429/529 处理、备用模型切换
- **后台任务**：慢命令异步执行，完成后通知 Agent
- **Cron 调度**：五段式 Cron，持久化存储，定时触发 Agent 任务
- **Hook 系统**：UserPromptSubmit / PreToolUse / PostToolUse / Stop，权限检查管道
- **Skill 系统**：Markdown 技能文件，按需加载
- **团队系统**：MessageBus 文件收件箱、队友线程、异步通信
- **协议系统**：结构化请求-响应、request_id 关联、shutdown/plan 握手机制
- **自主认领**：队友 IDLE 时自动扫描任务板并认领
- **Worktree 隔离**：git worktree 为每个任务创建独立分支和目录
- **MCP 插件**：外部工具动态发现与组装，支持 `mcp__server__tool` 命名空间

## 项目结构

```
AIAgent/
├── main.py                  # CLI 入口
├── agent/                   # 核心包
│   ├── config.py            # 配置常量、环境变量、API 客户端
│   ├── cron.py              # Cron 定时调度系统
│   ├── tasks.py             # 任务管理（Task CRUD、依赖图、状态机）
│   ├── memory.py            # 记忆系统（文件读写、索引、检索、合并）
│   ├── skills.py            # Skill 扫描与注册表
│   ├── tool_handlers.py     # 工具处理函数与分发映射
│   ├── tool_definitions.py  # 工具 JSON Schema 定义
│   ├── compression.py       # 四级上下文压缩管线
│   ├── background.py        # 后台任务管理
│   ├── recovery.py          # 错误恢复与重试逻辑
│   ├── hooks.py             # Hook 系统与权限检查
│   ├── prompts.py           # 系统提示词组装与缓存
│   ├── agent_loop.py        # 主循环与子代理
│   ├── mailbox.py           # MessageBus 消息总线
│   ├── protocol.py          # 协议系统（请求-响应状态机）
│   ├── teammates.py         # 队友生成、生命周期、自主认领
│   ├── worktree.py          # Git Worktree 隔离
│   ├── mcp.py               # MCP 客户端与工具池组装
│   └── terminal.py          # 终端安全输出（防提示符重叠）
└── skills/                  # 技能定义文件
```

## 快速开始

### 环境要求

- Python 3.11+
- DeepSeek API Key

### 安装

```bash
pip install openai python-dotenv pyyaml
```

### 配置

创建 `.env` 文件：

```env
DEEPSEEK_API_KEY=your_api_key_here
```

### 运行

```bash
python main.py
```

## 使用示例

### 基础对话

```
Agent (input) >> List all Python files in this project
```

### 任务管理

```
Agent (input) >> Create 3 tasks for building a REST API, then list them
```

### 团队协作

```
Agent (input) >> Spawn alice as a backend developer. Ask her to create schema.sql.
Then spawn bob as a tester. Ask him to verify the file.
```

### Worktree 隔离

```
Agent (input) >> Create two tasks, create worktrees for each, then spawn teammates.
Watch them auto-claim and work in isolated directories.
```

### MCP 外部工具

```
Agent (input) >> Connect to the docs MCP server and search for agent loop
```

### Cron 定时任务

```
Agent (input) >> Schedule a task to print the current date every 2 minutes
```

## 架构

```
用户输入 → events 队列 → main 主循环
                            │
                    ┌───────┴───────┐
                    │  agent_loop   │
                    │  (主循环)      │
                    └───────┬───────┘
                            │
        ┌───────────────────┼───────────────────┐
        ▼                   ▼                   ▼
   上下文压缩           LLM 调用            工具执行
   (L1-L4)          (带错误恢复)         (内置 + MCP)
        │                   │                   │
        └───────────────────┼───────────────────┘
                            ▼
                    ┌───────────────┐
                    │  Hook 管道     │
                    │  权限/日志/审计 │
                    └───────────────┘
```

## 许可证

MIT
