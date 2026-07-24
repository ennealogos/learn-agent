# 05 — 记忆系统 (`memory.py`)

## 概述

`memory.py` 实现了 AIAgent 的**长期记忆系统**，让 Agent 在跨会话、跨任务时保留关键信息。核心能力：

- YAML Frontmatter 元数据解析
- 记忆文件的 CRUD 与自动索引
- LLM 驱动的语义检索
- 对话记忆自动提取
- 记忆去重合并

## 记忆文件格式

每个记忆文件使用 Markdown + YAML Frontmatter 格式：

```markdown
---
name: Python 版本要求
description: 项目要求 Python 3.11+，不能使用 match 语句以外的 3.10 特性
type: user
---

项目需要在 Python 3.11 环境下运行。关键依赖包括 openai、pyyaml 等。

需要注意与 Python 3.10 的兼容性问题，特别是 match-case 语句。
```

**元数据字段**：
- `name`：记忆名称（自动转为 kebab-case 文件名）
- `description`：简短描述，用于索引和检索匹配
- `type`：记忆类型（`user` / `project` / `session`）

## 核心流程

### 1. 记忆索引重建 (`_rebuild_index`)

```python
def _rebuild_index():
    lines = []
    for f in sorted(MEMORY_DIR.glob("*.md")):
        if f.name == "MEMORY.md":
            continue
        raw = f.read_text()
        meta, body = _parse_frontmatter(raw)
        name = meta.get("name", f.stem)
        description = meta.get("description", body.split("\n")[0][:80])
        lines.append(f"- [{name}]({f.name}) - {description}")
    MEMORY_INDEX.write_text("\n".join(lines) + "\n" if lines else "")
```

**每次写入新记忆后自动触发**，保证 `MEMORY.md` 索引与实际文件同步。

### 2. 语义检索 (`select_relevant_memories`)

这是记忆系统最核心的功能——根据当前对话内容，智能选择相关的记忆。

```python
def select_relevant_memories(messages: list, max_items: int = 5) -> list[str]:
    # 收集最近的 3 条 user/assistant 消息
    recent_texts = [msg["content"] for msg in reversed(messages)
                    if msg["role"] in ["user", "assistant"]][:3]
    recent = " ".join(reversed(recent_texts))[:2000]
    
    # 构建记忆目录
    catalog = "\n".join(f"{i}: {f['name']} - {f['description']}" for i, f in enumerate(files))
    
    # LLM 语义匹配
    prompt = ("Given the recent conversation and the memory catalog below, "
              "select the indices of memories that are clearly relevant...")
    
    response = client.chat.completions.create(...)
    indices = json.loads(match.group())  # 解析 JSON 数组如 [0, 3]
```

**两级检索策略**：

| 策略 | 触发条件 | 方式 |
|------|---------|------|
| LLM 语义匹配 | 优先 | 让 LLM 根据对话内容和记忆目录选择相关记忆 |
| 关键词回退 | LLM 调用失败 | 提取对话中长度 > 3 的关键词，匹配记忆文件名和描述 |

**为什么用 LLM 做检索而不是向量数据库？**
1. 避免引入额外依赖（如 embedding 模型、向量数据库）
2. 记忆数量通常不多（几十条），LLM 的 context 窗口足够容纳完整目录
3. LLM 的理解能力远超关键词匹配

### 3. 记忆注入 (`load_memories`)

```python
def load_memories(messages: list) -> str:
    selected_files = select_relevant_memories(messages)
    parts = ["<relevant_memories>"]
    for filename in selected_files:
        content = read_memory_file(filename)
        if content:
            parts.append(content)
    parts.append("</relevant_memories>")
    return "\n\n".join(parts)
```

检索到的记忆被包裹在 `<relevant_memories>` 标签中，注入到系统提示词之前。

### 4. 记忆提取 (`extract_memories`)

```python
def extract_memories(messages: list):
    dialogue_parts = [f"{msg['role']}: {msg['content']}" 
                      for msg in messages[-10:] 
                      if isinstance(msg.get("content"), str)]
    dialogue = "\n".join(dialogue_parts)
    
    # LLM 分析对话，提取可记忆的信息
    prompt = ("Extract key facts, decisions, constraints, and learnings "
              "from this dialogue. Format each item as:\n"
              "name: <short title>\ndescription: <one-line summary>\n"
              "content: <full detail>")
    
    # 与已有记忆比对，避免重复
    existing = [f"{m['name']}: {m['description']}" for m in existing_memories]
```

**提取策略**：
- 只分析最近 10 条消息
- 让 LLM 提取"事实、决策、约束、经验教训"
- 与已有记忆做**去重比对**，避免存储重复内容

### 5. 记忆合并 (`consolidate_memories`)

当记忆数量超过 `CONSOLIDATE_THRESHOLD` 时，调用 LLM 进行**记忆合并**：
- 合并相似或重叠的记忆
- 更新过时的信息
- 删除不再相关的内容

---

## Frontmatter 解析

```python
def _parse_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        meta = {}
    return meta, parts[2].strip()
```

**关键处理**：
- `split("---", 2)`：只切分两次，避免正文中的 `---` 被误切
- `yaml.safe_load`：安全加载（不允许任意 Python 对象）
- 解析失败返回空元数据，不中断流程

## CRUD 操作

| 操作 | 函数 | 说明 |
|------|------|------|
| 写入 | `write_memory_file(name, type, description, body)` | 自动转 kebab-case → 重建索引 |
| 读取 | `read_memory_file(filename)` | 返回完整内容 |
| 索引 | `read_memory_index()` | 读取 MEMORY.md |
| 列表 | `list_memory_files()` | 返回所有记忆文件的元数据 |

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `agent_loop.py` | 每轮开始调用 `load_memories()`，结束时调用 `extract_memories()` + `consolidate_memories()` |
| `prompts.py` | 记忆内容通过 `context["memories"]` 注入系统提示词 |
| `config.py` | 存储目录 `MEMORY_DIR`、索引路径 `MEMORY_INDEX`、合并阈值 `CONSOLIDATE_THRESHOLD` |

## 设计要点

1. **文件即数据库**：没有外部依赖，Markdown 文件即可存储
2. **自动索引**：每次写入后重建索引，保证一致性
3. **语义检索 > 关键词**：用 LLM 理解对话意图来匹配记忆
4. **信息不丢失**：提取/合并只是优化存储，不会丢弃原始对话（对话转录由 compression 模块负责）
5. **去重优先**：提取时主动与已有记忆比对，避免冗余
