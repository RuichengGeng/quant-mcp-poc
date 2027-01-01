"""Describe registered tools to the agent without flooding its prompt."""
from __future__ import annotations

import json
import re
from typing import Any

from quant_mcp.knowledge import Knowledge
from quant_mcp.scripts import Script

GENERAL = "general"
# A small registry is described in full, a medium one by summary line, and a
# large one by category only. Anything left out is found with search_tools.
MAX_FULL_CHARS = 16_000
MAX_SUMMARY_CHARS = 16_000
MAX_KNOWLEDGE_CHARS = 30_000


def _type(schema: dict) -> str:
    if "$ref" in schema:
        return schema["$ref"].split("/")[-1]
    if "anyOf" in schema:
        return " | ".join(dict.fromkeys(_type(branch) for branch in schema["anyOf"]))
    return schema.get("type", "any")


def signature(spec: dict) -> str:
    schema = spec["input_schema"]
    required = schema.get("required", [])
    fields = sorted(schema["properties"].items(), key=lambda item: item[0] not in required)
    return spec["name"] + "(" + ", ".join(
        f"{name}: {_type(field)}" + ("" if name in required else f" = {field.get('default')!r}")
        for name, field in fields) + ")" + (f" -> {spec['returns']}" if spec.get("returns") else "")


STOPWORDS = frozenset("a an and are at by for from get how in is of on or the to what which with".split())


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _matches(term: str, words: set[str]) -> bool:
    """Exact word, abbreviation ("vol" finds volatility) or ending ("options" finds option)."""
    return term in words or any((len(term) >= 3 and word.startswith(term)) or
                                (len(word) >= 4 and term.startswith(word)) for word in words)


def _score(terms: set[str], name: str, body: str) -> int:
    name_words, body_words = _words(name), _words(body)
    return sum(3 * _matches(term, name_words) + _matches(term, body_words) for term in terms)


def _within(category: str, parent: str) -> bool:
    return not parent or category == parent or category.startswith(parent + "/")


class Catalog:
    def __init__(self, functions: list[dict], categories: dict[str, str], knowledge: Knowledge,
                 scripts: dict[str, Script] | None = None):
        self.functions = {spec["name"]: spec for spec in functions}
        self.categories = categories
        self.knowledge = knowledge
        self.scripts = scripts or {}

    @staticmethod
    def _summary(spec: dict) -> str:
        line = " ".join(spec["description"].strip().split("\n\n")[0].split())
        return line if len(line) <= 200 else line[:197] + "..."

    def describe(self, name: str) -> str:
        """Everything needed to call one tool or script correctly."""
        if name in self.scripts:
            spec = self.scripts[name].spec
            return f"{signature(spec)}\n{spec['description']}\nSource:\n{self.scripts[name].source}"
        if name not in self.functions:
            raise ValueError(f"Unknown tool {name!r}; use search_tools to find the right name")
        spec = self.functions[name]
        schema = spec["input_schema"]
        # The signature already says everything about simple arguments.
        detail = f"\nArgument JSON schema: {json.dumps(schema)}" if "$defs" in schema or "enum" in str(schema) else ""
        return f"{signature(spec)}\ncategory: {spec['category']}\n{spec['description']}{detail}"

    def _groups(self) -> dict[str, list[dict]]:
        groups: dict[str, list[dict]] = {}
        for spec in self.functions.values():
            groups.setdefault(spec["category"], []).append(spec)
        return dict(sorted(groups.items()))

    def overview(self) -> str:
        """The tool section of the prompt, at the most detail that stays small."""
        groups = self._groups()

        def heading(category, specs):
            text = self.categories.get(category, "")
            return f"## {category} ({len(specs)} tools)" + (f": {text}" if text else "")

        def listing(line):
            return "\n".join(part for category, specs in groups.items()
                             for part in (heading(category, specs), *map(line, specs)))

        if not groups:
            return "No tools are registered."
        full = listing(lambda spec: self.describe(spec["name"]))
        if len(full) <= MAX_FULL_CHARS:
            return "Complete descriptions; describe_tool adds nothing to them.\n" + full
        brief = listing(lambda spec: f"- {signature(spec)}: {self._summary(spec)}")
        if len(brief) <= MAX_SUMMARY_CHARS:
            return ("Summaries only. Print describe_tool(name) before the first use of a tool.\n" + brief)
        return ("Too many tools to list. Find them with search_tools(query, category), then print "
                "describe_tool(name) before the first use.\n"
                + "\n".join(heading(category, specs) for category, specs in groups.items()))

    def matching_knowledge(self, request: str, limit: int = 2) -> list[str]:
        """Knowledge files that clearly fit the request, best first."""
        terms = _words(request) - STOPWORDS
        scored = {name: _score(terms, name, topic.description) for name, topic in self.knowledge.topics.items()}
        best = sorted(scored, key=lambda name: -scored[name])[:limit]
        return [name for name in best if scored[name] >= 3]

    def knowledge_overview(self, request: str) -> str:
        """All files in full while they are small, so that none is skipped; otherwise an index."""
        topics = self.knowledge.topics

        def full(names):
            return "\n\n".join(f"<knowledge name=\"{name}\">\n{topics[name].content}\n</knowledge>" for name in names)

        if sum(len(topic.content) for topic in topics.values()) <= MAX_KNOWLEDGE_CHARS:
            return "Every file is included in full; read_knowledge adds nothing.\n" + full(topics)
        closest = self.matching_knowledge(request)
        return (self.knowledge.index() + "\nPrint read_knowledge(name) for any other file that fits the request."
                + (f"\nThe closest to this request, in full:\n{full(closest)}" if closest else ""))

    def _script_line(self, script: Script) -> str:
        return f"- {signature(script.spec)} [{script.category}]: {script.spec['description']}"

    def scripts_overview(self, request: str) -> str:
        """Approved scripts for the prompt, pointing out the closest to the request."""
        if not self.scripts:
            return ""
        terms = _words(request) - STOPWORDS
        scored = {name: _score(terms, name, f"{script.category} {script.fields['description']} "
                                            f"{script.fields.get('use_when', '')}")
                  for name, script in self.scripts.items()}
        closest = [name for name in sorted(scored, key=lambda name: -scored[name]) if scored[name] >= 3][:3]
        listing = "\n".join(map(self._script_line, self.scripts.values()))
        if len(listing) > MAX_FULL_CHARS:
            listing = "\n".join([f"{len(self.scripts)} scripts; find others with search_tools.",
                                 *(self._script_line(self.scripts[name]) for name in closest)])
        return listing + (f"\nClosest to this request by keywords: {', '.join(closest)}" if closest else "")

    def search(self, query: str = "", category: str = "", limit: int = 15) -> dict[str, Any]:
        if not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50")
        category = category.strip("/")
        known = set(self.categories) | {spec["category"] for spec in self.functions.values()} | {
            topic.category for topic in self.knowledge.topics.values()} | {
            script.category for script in self.scripts.values()}
        if category and not any(_within(item, category) for item in known):
            raise ValueError(f"Unknown category {category!r}. Available: {', '.join(sorted(known))}")
        terms = _words(query) - STOPWORDS

        def rank(items):
            scored = [(_score(terms, item["name"], f"{item['category']} {item['text']}"), item) for item in items
                      if _within(item["category"], category)]
            found = sorted((pair for pair in scored if pair[0] or not terms), key=lambda pair: -pair[0])
            return [item for _, item in found]

        tools = rank([{"name": spec["name"], "category": spec["category"], "text": spec["description"],
                       "call": signature(spec), "summary": self._summary(spec)}
                      for spec in self.functions.values()])
        topics = rank([{"name": topic.name, "category": topic.category, "text": topic.description}
                       for topic in self.knowledge.topics.values()])
        scripts = rank([{"name": script.name, "category": script.category, "text": script.spec["description"],
                         "line": self._script_line(script)} for script in self.scripts.values()])
        return {
            "approved_scripts": [item["line"] for item in scripts[:limit]],
            "tools": [{key: item[key] for key in ("call", "category", "summary")} for item in tools[:limit]],
            "more_tools": max(0, len(tools) - limit),
            "knowledge": [{"name": item["name"], "description": item["text"]} for item in topics[:limit]],
        }
