from dataclasses import dataclass
from pathlib import Path

import yaml
from langchain.tools import ToolRuntime, tool
from langchain_core.tools import BaseTool

from personal_agent.context import UserContext

SKILL_FILE_NAME = "SKILL.md"
OWNER_VISIBILITY = "owner"


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    directory: Path
    owner_only: bool = False

    @property
    def body(self) -> str:
        _, body = _split_frontmatter((self.directory / SKILL_FILE_NAME).read_text(encoding="utf-8"))
        return body.strip()

    def extra_files(self) -> list[str]:
        return sorted(
            str(path.relative_to(self.directory))
            for path in self.directory.rglob("*")
            if path.is_file() and path.name != SKILL_FILE_NAME
        )


def _split_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    _, frontmatter, body = text.split("---", 2)
    return yaml.safe_load(frontmatter) or {}, body


def discover_skills(skills_dir: Path, include_owner_only: bool = True) -> dict[str, Skill]:
    skills: dict[str, Skill] = {}
    if not skills_dir.exists():
        return skills
    for skill_file in sorted(skills_dir.glob(f"*/{SKILL_FILE_NAME}")):
        metadata, _ = _split_frontmatter(skill_file.read_text(encoding="utf-8"))
        skill = Skill(
            name=str(metadata.get("name") or skill_file.parent.name),
            description=str(metadata.get("description", "")).strip(),
            directory=skill_file.parent,
            owner_only=metadata.get("visibility") == OWNER_VISIBILITY,
        )
        if include_owner_only or not skill.owner_only:
            skills[skill.name] = skill
    return skills


def render_skill_index(skills: dict[str, Skill]) -> str:
    if not skills:
        return "(目前沒有任何 skill)"
    return "\n".join(f"- {skill.name}: {skill.description}" for skill in skills.values())


def build_skill_tools(skills_dir: Path) -> list[BaseTool]:
    def _visible_skills(runtime: ToolRuntime[UserContext]) -> dict[str, Skill]:
        return discover_skills(skills_dir, include_owner_only=runtime.context.is_owner)

    @tool
    def load_skill(name: str, runtime: ToolRuntime[UserContext]) -> str:
        """Load the full instructions and knowledge of a skill by its name. Call this before answering anything a skill in the index covers."""
        skills = _visible_skills(runtime)
        skill = skills.get(name)
        if skill is None:
            return f"找不到 skill「{name}」。可用的 skill：{', '.join(skills) or '無'}"
        extra = skill.extra_files()
        listing = "\n\n[此 skill 的其他檔案，可用 read_skill_file 讀取]\n" + "\n".join(extra) if extra else ""
        return skill.body + listing

    @tool
    def read_skill_file(name: str, path: str, runtime: ToolRuntime[UserContext]) -> str:
        """Read an additional file that belongs to a skill, using the relative path listed by load_skill."""
        skill = _visible_skills(runtime).get(name)
        if skill is None:
            return f"找不到 skill「{name}」。"
        target = (skill.directory / path).resolve()
        if not target.is_relative_to(skill.directory.resolve()) or not target.is_file():
            return f"skill「{name}」裡沒有檔案「{path}」。"
        return target.read_text(encoding="utf-8")

    return [load_skill, read_skill_file]
