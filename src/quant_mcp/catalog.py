"""Describe registered tools to the agent without flooding its prompt."""
from __future__ import annotations

import json
import re
from typing import Any

from quant_mcp.knowledge import Knowledge

GENERAL = "general"
# A small registry is described in full, a medium one by summary line, and a
# large one by category only. Anything left out is found with search_tools.
MAX_FULL_CHARS = 8_000
MAX_SUMMARY_CHARS = 16_000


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
        for name, field in fields) + ")"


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
    def __init__(self, functions: list[dict], categories: dict[str, str], knowledge: Knowledge):
        self.functions = {spec["name"]: spec for spec in functions}
        self.categories = categories
        self.knowledge = knowledge

    @staticmethod
    def _summary(spec: dict) -> str:
        line = " ".join(spec["description"].strip().split("\n\n")[0].split())
        return line if len(line) <= 200 else line[:197] + "..."

    def describe(self, name: str) -> str:
        """Everything needed to call one tool correctly."""
        if name not in self.functions:
            raise ValueError(f"Unknown tool {name!r}; use search_tools to find the right name")
        spec = self.functions[name]
        return (f"{signature(spec)}\ncategory: {spec['category']}\n{spec['description']}\n"
                f"Argument JSON schema: {json.dumps(spec['input_schema'])}")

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
            return full
        brief = listing(lambda spec: f"- {signature(spec)}: {self._summary(spec)}")
        if len(brief) <= MAX_SUMMARY_CHARS:
            return ("Summaries only. Print describe_tool(name) before the first use of a tool.\n" + brief)
        return ("Too many tools to list. Find them with search_tools(query, category), then print "
                "describe_tool(name) before the first use.\n"
                + "\n".join(heading(category, specs) for category, specs in groups.items()))

    def search(self, query: str = "", category: str = "", limit: int = 15) -> dict[str, Any]:
        if not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50")
        category = category.strip("/")
        known = set(self.categories) | {spec["category"] for spec in self.functions.values()} | {
            topic.category for topic in self.knowledge.topics.values()}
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
        return {
            "tools": [{key: item[key] for key in ("call", "category", "summary")} for item in tools[:limit]],
            "more_tools": max(0, len(tools) - limit),
            "knowledge": [{"name": item["name"], "description": item["text"]} for item in topics[:limit]],
        }
