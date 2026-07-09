"""
记忆系统：YAML 元数据解析、记忆文件 CRUD、索引、检索、提取、合并。
"""

import json
import random
import re
import time

import yaml

from .config import MEMORY_DIR, MEMORY_INDEX, PRIMARY_MODEL, CONSOLIDATE_THRESHOLD, client


# ---------- YAML Frontmatter 解析 ----------
def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """解析 YAML 元数据（Frontmatter）。返回 (meta, body)。
    根据 "---" 切分两次：第一次 "---" 之前为空，中间为 YAML，之后为正文。
    """
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)          # 根据 "---" 切分两次
    if len(parts) < 3:
        return {}, text
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        meta = {}
    return meta, parts[2].strip()


# ---------- 记忆文件 CRUD ----------
def write_memory_file(name: str, mem_type: str, description: str, body: str):
    """写入带 YAML 元数据的记忆文件。自动将 name 转为 kebab-case 文件名。"""
    slug = name.lower().replace(" ", "-").replace("/", "-")
    filename = f"{slug}.md"
    filepath = MEMORY_DIR / filename
    filepath.write_text(
        f"---\nname: {name}\ndescription: {description}\ntype: {mem_type}\n---\n\n{body}\n"
    )
    _rebuild_index()
    return filepath


def _rebuild_index():
    """写入新记忆后，自动利用所有记忆文件重建 MEMORY.md 中的文件索引。
    每行格式：- [文件名](带后缀的文件名) - 文件描述
    """
    lines = []
    for f in sorted(MEMORY_DIR.glob("*.md")):
        if f.name == "MEMORY.md":
            continue  # MEMORY.md 不需要加入索引
        raw = f.read_text()
        meta, body = _parse_frontmatter(raw)
        name = meta.get("name", f.stem)     # f.stem: 获取不包含后缀的纯文件名
        # 获取描述，如果没有则从正文第一行截取 80 字作为描述
        description = meta.get("description", body.split("\n")[0][:80])
        lines.append(f"- [{name}]({f.name}) - {description}")
    MEMORY_INDEX.write_text("\n".join(lines) + "\n" if lines else "")


def read_memory_index() -> str:
    """读取 MEMORY.md 索引内容。"""
    if not MEMORY_INDEX.exists():
        return ""
    text = MEMORY_INDEX.read_text().strip()
    return text if text else ""


def read_memory_file(filename: str) -> str:
    """读取指定记忆文件的完整内容。"""
    path = MEMORY_DIR / filename
    if not path.exists():
        return "Memory file does not exist."
    return path.read_text()


def list_memory_files() -> list[dict]:
    """列出所有记忆文件的元数据。"""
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


# ---------- 记忆检索 ----------
def select_relevant_memories(messages: list, max_items: int = 5) -> list[str]:
    """通过将最近的对话与记忆的名称和描述进行匹配，选择相关的记忆文件。
    优先使用 LLM 调用进行语义匹配；若 LLM 调用失败，回退为关键词匹配。
    """
    files = list_memory_files()
    if not files:
        return []

    # 收集最近对话的高意图文本（倒序取最近 3 条 user/assistant 消息）
    recent_texts = []
    for msg in reversed(messages):
        role = msg.get("role", "")
        if role in ["user", "assistant"]:
            content = msg.get("content", "")
            if isinstance(content, str) and content.strip():
                recent_texts.append(content.strip())
                if len(recent_texts) >= 3:
                    break

    # 反转为正确的顺序，并只截取前 2000 字符，保证核心意图不丢失
    recent = " ".join(reversed(recent_texts))[:2000]
    if not recent.strip():
        return []

    # 构建记忆目录
    catalog_lines = [f"{i}: {f['name']} - {f['description']}" for i, f in enumerate(files)]
    catalog = "\n".join(catalog_lines)

    # 构建 LLM 提示词，让模型从目录中选择相关记忆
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
        text = response.choices[0].message.content or ""
        match = re.search(r"\[.*?\]", text, re.DOTALL)
        if match:
            indices = json.loads(match.group())
            selected = []
            for idx in indices:
                if isinstance(idx, int) and 0 <= idx < len(files):
                    selected.append(files[idx]["filename"])
                    if len(selected) >= max_items:
                        break
            return selected
    except Exception:
        pass

    # 关键词回退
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
    """加载相关记忆并格式化为上下文片段。"""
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


# ---------- 记忆提取 ----------
def extract_memories(messages: list):
    """从最近的对话中提取新记忆。每一轮 agent loop 结束时调用一次。
    提取最近的 10 条消息作为分析素材，与已有记忆比对避免重复。
    """
    dialogue_parts = []
    # 提取最近的 10 条消息
    for msg in messages[-10:]:
        role = msg.get("role", "?")
        content = msg.get("content", "")
        if isinstance(content, str) and content.strip():
            dialogue_parts.append(f"{role}: {content}")
    dialogue = "\n".join(dialogue_parts)

    if not dialogue.strip():
        return

    # 检查已有的记忆，避免重复
    existing_memories = list_memory_files()
    existing_descrip = (
        "\n".join(f"- {m['name']}: {m['description']}" for m in existing_memories)
        if existing_memories else "(none)"
    )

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

    try:
        response = client.chat.completions.create(
            model=PRIMARY_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=800
        )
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


# ---------- 记忆合并 ----------
def consolidate_memories():
    """当记忆文件数量超过 CONSOLIDATE_THRESHOLD 阈值时，合并重复或过时的记忆文件。
    通过 LLM 调用对现有记忆进行去重、清理和合并。
    """
    old_files = list_memory_files()
    if len(old_files) < CONSOLIDATE_THRESHOLD:
        return

    catalog = "\n\n".join(
        f"** {f['filename']}\nname: {f['name']}\ndescription: {f['description']}"
        f"\ntype: {f['type']}\n{f['body']}"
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
            messages=[{"role": "user", "content": prompt}],
            max_tokens=3000
        )
        text = response.choices[0].message.content
        match = re.search(r"\[.*\]", text, re.DOTALL)
        if not match:
            return
        items = json.loads(match.group())

        for f in MEMORY_DIR.glob("*.md"):
            if f.name != "MEMORY.md":
                f.unlink()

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
