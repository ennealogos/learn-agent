# 14 — Skill 技能系统 (`skills.py`)

## 概述

`skills.py` 实现了 **Skill 技能系统**——一种 Markdown 格式的领域知识包，Agent 可以按需加载。Skill 文件包含特定领域的指令、最佳实践和工具使用指南。

## 设计动机

Agent 的 System Prompt 是有限的——你不可能把所有领域的知识都塞进提示词中。Skill 系统提供了一种**按需加载**的机制：
- 用户说"审查代码" → 自动加载 `code-review` Skill
- 用户说"构建 MCP 服务" → 自动加载 `mcp-builder` Skill

## Skill 文件格式

每个 Skill 是一个包含 YAML Frontmatter 的 Markdown 文件：

```
skills/
├── agent-builder/
│   └── SKILL.md
├── code-review/
│   └── SKILL.md
├── mcp-builder/
│   └── SKILL.md
└── pdf/
    └── SKILL.md
```

**SKILL.md 格式**：
```markdown
---
name: code-review
description: 代码审查指南，包括常见问题检查清单和最佳实践
---

# Code Review Skill

## 检查清单
1. 命名规范
2. 错误处理
3. 安全性
...
```

## 核心实现

### Skill 扫描与注册

```python
SKILL_REGISTRY = {}  # 全局技能注册表

def _scan_skills():
    """扫描 skills/ 目录，将技能元数据与内容存入注册表。"""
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
            description = meta.get("description", raw.split("\n")[0].lstrip("#").strip())
            SKILL_REGISTRY[name] = {
                "name": name,
                "description": description,
                "content": raw
            }

# 模块加载时自动扫描
_scan_skills()
```

**自动扫描**：模块导入时立即扫描，无需手动初始化。

### Skill 列表

```python
def list_skills() -> str:
    if not SKILL_REGISTRY:
        return "(no skills found)"
    return "\n".join(
        f"- **{s['name']}: {s['description']}**"
        for s in SKILL_REGISTRY.values()
    )
```

让 LLM 可以看到所有可用的 Skill，决定要加载哪一个。

### Skill 加载

```python
def load_skill(name: str) -> str:
    skill = SKILL_REGISTRY.get(name)
    if not skill:
        return f"Skill: {name} not found!"
    return skill["content"]
```

返回完整的 Skill 内容，LLM 将其作为上下文的一部分来指导后续操作。

## 内容格式

`SKILL.md` 的内容可以是：
- **指令**：告诉 Agent 如何操作
- **检查清单**：结构化的验证步骤
- **最佳实践**：特定领域的编码规范
- **工具说明**：特定工具的用法指南
- **模板**：代码或配置模板

## 与记忆系统的区别

| 特性 | Skill | Memory |
|------|-------|--------|
| 来源 | 预定义（开发者编写） | 自动提取（对话中学习） |
| 存储位置 | `skills/` 目录 | `.memory/` 目录 |
| 加载方式 | Agent 主动调用 `load_skill` | 系统自动检索注入 |
| 内容类型 | 指令和流程 | 事实和决策 |
| 更新频率 | 较少（手动维护） | 频繁（自动提取+合并） |

## 与其他模块的互动

| 模块 | 互动方式 |
|------|---------|
| `tool_handlers.py` | `load_skill` 工具注册在 `BASE_TOOLHANDLERS` |
| `tool_definitions.py` | `load_skill` 工具定义在 `BASE_TOOLS` |
| `memory.py` | 共用 `_parse_frontmatter()` 解析 YAML |

## 设计要点

1. **Markdown 优先**：Skill 文件是纯 Markdown，方便人类编写和版本控制
2. **自动发现**：模块加载时扫描，无需配置文件
3. **元数据驱动**：YAML Frontmatter 提供结构化元数据（名称、描述）
4. **目录隔离**：每个 Skill 一个目录，可包含额外资源文件
5. **按需加载**：只有 Agent 主动调用时才加载完整内容，节省上下文
