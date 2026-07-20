"""
工具 JSON Schema 定义：BASE_TOOLS、TOOLS、SUB_TOOLS。
"""

from .tool_handlers import WORKER_TOOLS_NAMES

# ======================================================
#   基础工具定义
# ======================================================

BASE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Run a shell command.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The shell command to execute."
                    },
                    "run_in_background": {
                        "type": "boolean",
                        "description": "Set to true for slow, long-running commands (e.g., npm install, pip install, build, make). This runs the command asynchronously, returning a background task ID immediately so you can proceed with other work. You will be notified when it finishes."
                    }
                },
                "required": ["command"]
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
                                "content": {"type": "string"},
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
                    "name": {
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
            "name": "list_crons",
            "description": "List all registered cron jobs.",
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
            "name": "cancel_cron",
            "description": "Cancel a cron job by ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {
                        "type": "string",
                        "description": "Id of the job to cancel."
                    }
                },
                "required": ["job_id"]
            }
        }
    }
]

# ======================================================
#   扩展工具（任务系统 + 子代理）
# ======================================================

TASK_TOOLS = [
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
                        "description": "The prompt for subagent, describing the task to do."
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
    },
    {
        "type": "function",
        "function": {
            "name": "spawn_teammate",
            "description": "Spawn a teammate agent in a background thread to handle work in parallel.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Short name for the teammate (e.g. 'alice', 'bob')."
                    },
                    "role": {
                        "type": "string",
                        "description": "The role assigned to the teammate (e.g. 'backend developer', 'tester')."
                    },
                    "prompt": {
                        "type": "string",
                        "description": "The task description for the teammate to work on."
                    }
                },
                "required": ["name", "role", "prompt"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "send_message",
            "description": "Send a message to a teammate agent via the message bus.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {
                        "type": "string",
                        "description": "Name of the target agent to send the message to."
                    },
                    "content": {
                        "type": "string",
                        "description": "The message content to send."
                    }
                },
                "required": ["to", "content"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "check_inbox",
            "description": "Check an agent's inbox for messages from teammates. Reads and consumes all pending messages.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Name of the agent whose inbox to check (e.g. 'lead')."
                    }
                },
                "required": ["name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "request_shutdown",
            "description": "Request a teammate to shut down gracefully.",
            "parameters": {
                "type": "object",
                "properties": {
                    "teammate": {
                        "type": "string",
                        "description": "Name of teammate to request shutdown."
                    }
                },
                "required": ["teammate"]
            }
        }
    },
        {
        "type": "function",
        "function": {
            "name": "request_plan",
            "description": "Ask a teammate to submit a plan for review.",
            "parameters": {
                "type": "object",
                "properties": {
                    "teammate": {
                        "type": "string",
                        "description": "Name of teamate."
                    },
                    "task": {
                        "type": "string",
                        "description": "The task need to plan."
                    }
                },
                "required": ["teammate", "task"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "review_plan",
            "description": "Approve or reject a submitted plan by request_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "request_id": {
                        "type": "string",
                        "description": "The id of the plan request."
                    },
                    "approve": {
                        "type": "boolean",
                        "description": "Approve or Reject."
                    },
                    "feedback": {
                        "type": "string",
                        "description": "feedback for the plan."
                    }
                },
                "required": ["request_id", "approve"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_worktree",
            "description": "Create an isolated git worktree with its own branch.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Name for the worktree."
                    },
                    "task_id": {
                        "type": "string",
                        "description": "The id of task to bind to worktree."
                    },
                },
                "required": ["name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "remove_worktree",
            "description": "Remove a worktree. Refuses if uncommitted changes unless discard_changes=true.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Name for the worktree."
                    },
                    "discard_changes": {
                        "type": "boolean",
                        "description": "Discard the uncommitted changes if True."
                    },
                },
                "required": ["name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "keep_worktree",
            "description": "Keep a worktree for manual review.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Name for the worktree."
                    },
                },
                "required": ["name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "connect_mcp",
            "description": "Connect to an MCP server (docs, deploy) and discover its tools.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string", 
                        "description": "Server name (e.g. 'docs', 'deploy')."}
                },
                "required": ["name"]
            }
        }
    }
]

# 完整工具列表
TOOLS = BASE_TOOLS + TASK_TOOLS

# 子代理工具（仅执行层工具）
SUB_TOOLS = [
    tool for tool in BASE_TOOLS
    if tool["function"]["name"] in WORKER_TOOLS_NAMES
]
