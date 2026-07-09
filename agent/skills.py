"""
Skill 系统：扫描技能目录、注册表管理、加载技能内容。
"""

from .config import SKILLS_DIR, SKILL_REGISTRY
from .memory import _parse_frontmatter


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
            description = meta.get(
                "description",
                raw.split("\n")[0].lstrip("#").strip()
            )
            SKILL_REGISTRY[name] = {
                "name": name,
                "description": description,
                "content": raw
            }


# 模块加载时自动扫描
_scan_skills()


def list_skills() -> str:
    """列出所有已注册的 Skill。"""
    if not SKILL_REGISTRY:
        return "(no skills found)"
    return "\n".join(
        f"-    **{s['name']}: {s['description']}** "
        for s in SKILL_REGISTRY.values()
    )


def load_skill(name: str) -> str:
    """根据名称加载 Skill 完整内容。"""
    skill = SKILL_REGISTRY.get(name)
    if not skill:
        return f"Skill: {name} not found!"
    return skill["content"]
