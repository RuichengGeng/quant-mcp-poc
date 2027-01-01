"""Domain knowledge files that the coding agent reads while it works.

A knowledge directory holds Markdown files. ``always.md`` at its root is part of
every task. Every other file is listed by name and description, and opened by the
agent when relevant. Files are read again for each task, so edits need no restart.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

BUILTIN_DIR = Path(__file__).resolve().parent / "builtin_knowledge"
MAX_FILE_CHARS = 40_000
FIELDS = {"name", "category", "description"}


@dataclass(frozen=True)
class Topic:
    name: str
    category: str
    description: str
    content: str


@dataclass(frozen=True)
class Knowledge:
    always: str
    topics: dict[str, Topic]

    def read(self, name: str) -> str:
        if name not in self.topics:
            raise ValueError(f"Unknown knowledge file {name!r}. Available: {', '.join(self.topics) or 'none'}")
        return self.topics[name].content

    def index(self) -> str:
        return "\n".join(f"- {t.name} [{t.category}]: {t.description}" for t in self.topics.values())


def _parse(path: Path, root: Path) -> Topic:
    text = _read(path)
    fields: dict[str, str] = {}
    if text.startswith("---\n"):
        header, separator, body = text[4:].partition("\n---\n")
        if not separator:
            raise ValueError(f"Knowledge file {path}: the header has no closing '---' line")
        # Plain "key: value" lines, so descriptions may contain colons or quotes.
        for line in filter(str.strip, header.splitlines()):
            key, colon, value = line.partition(":")
            if not colon or key.strip() not in FIELDS:
                raise ValueError(f"Knowledge file {path}: header lines must be one of {sorted(FIELDS)}, got {line!r}")
            fields[key.strip()] = value.strip()
        text = body
    if not fields.get("description"):
        raise ValueError(f"Knowledge file {path}: add a header with a description of when to use it")
    folder = path.parent.relative_to(root).as_posix()
    return Topic(fields.get("name") or path.stem,
                 fields.get("category") or ("general" if folder == "." else folder),
                 fields["description"], text.strip())


def _read(path: Path) -> str:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    if len(text) > MAX_FILE_CHARS:
        raise ValueError(f"Knowledge file {path} exceeds {MAX_FILE_CHARS} characters; split it by topic")
    return text


def load_knowledge(directories: list[Path | str]) -> Knowledge:
    """Merge directories in order; a later topic replaces an earlier one by name."""
    always: list[str] = []
    topics: dict[str, Topic] = {}
    for directory in directories:
        root = Path(directory).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"Knowledge directory does not exist: {root}")
        found: dict[str, Topic] = {}
        for path in sorted(root.rglob("*.md")):
            if path == root / "always.md":
                always.append(_read(path).strip())
                continue
            topic = _parse(path, root)
            if topic.name in found:
                raise ValueError(f"Knowledge name {topic.name!r} is used twice in {root}")
            found[topic.name] = topic
        topics.update(found)
    ordered = sorted(topics.values(), key=lambda t: (t.category, t.name))
    return Knowledge("\n\n".join(always), {t.name: t for t in ordered})
