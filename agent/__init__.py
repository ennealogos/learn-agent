"""
Agent 核心包。

模块结构：
- config:       配置常量、环境变量、API 客户端
- cron:         Cron 定时调度系统
- tasks:        任务管理（Task CRUD、依赖图）
- memory:       记忆系统（文件读写、索引、检索）
- skills:       Skill 扫描与注册表
- tool_handlers: 工具处理函数与分发映射
- tool_definitions: 工具 JSON Schema 定义
- compression:  四级上下文压缩管线
- background:   后台任务管理
- recovery:     错误恢复与重试
- hooks:        Hook 系统与权限检查
- prompts:      系统提示词组装
- agent_loop:   主循环与子代理
"""

from .config import (
    WORKDIR, PRIMARY_MODEL, FALLBACK_MODEL, client,
    CURRENT_TODOS, SKILL_REGISTRY, agent_lock,
)
from .agent_loop import (
    agent_loop, run_agent_turn_locked,
    init_session_context, session_history, session_context,
)
from .tool_definitions import TOOLS, SUB_TOOLS, BASE_TOOLS
from .tool_handlers import TOOLHANDLERS, SUB_TOOLHANDLERS, execute_tool
