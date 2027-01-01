"""Tool categories and knowledge files, as the coding agent sees them."""
import asyncio
import json
from pathlib import Path

import pytest

from quant_mcp.agent.registered import run_registered_task
from quant_mcp.catalog import MAX_SUMMARY_CHARS, Catalog
from quant_mcp.framework import MCPFramework
from quant_mcp.knowledge import BUILTIN_DIR, Knowledge, load_knowledge
from test_framework import office, scripted_model  # noqa: F401 (pytest fixture)


def spec(name, category, description, **properties):
    return {"name": name, "category": category, "description": description, "execution": "in_process",
            "target": None, "timeout_seconds": 5,
            "input_schema": {"properties": properties or {"as_of": {"type": "string"}},
                             "required": list(properties) or ["as_of"]}}


TOOLS = [
    spec("get_trader_pnl", "risk_metrics", "Official daily P&L.\n\nLong private detail."),
    spec("get_term_structure", "market_data", "Forward curve for all contract months."),
    spec("price_option", "analytics/pricing", "Price with Black-Scholes using annual volatility."),
    spec("build_factor", "analytics/risk_factors", "Construct shocks from prices."),
]


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_builtin_knowledge_covers_the_core_topics():
    knowledge = load_knowledge([BUILTIN_DIR])
    assert knowledge.always
    assert set(knowledge.topics) == {
        "value_at_risk", "var_change", "pnl_and_drawdown", "risk_factors", "black_scholes",
        "forward_curves", "oil", "natural_gas", "power", "base_metals", "precious_metals"}
    assert {t.category for t in knowledge.topics.values()} == {"risk", "pricing", "commodities"}


def test_own_knowledge_extends_and_overrides_builtin(tmp_path):
    write(tmp_path, "always.md", "House rule.")
    write(tmp_path, "house/var.md", '---\nname: value_at_risk\ndescription: Our VaR: "99%" only\n---\nHouse VaR')
    knowledge = load_knowledge([BUILTIN_DIR, tmp_path])
    assert knowledge.always.endswith("House rule.") and len(knowledge.always) > 100
    topic = knowledge.topics["value_at_risk"]
    assert (topic.category, topic.description, topic.content) == ("house", 'Our VaR: "99%" only', "House VaR")
    with pytest.raises(ValueError, match="Available: .*oil"):
        knowledge.read("unknown")


@pytest.mark.parametrize("text, message", [
    ("No header", "description"),
    ("---\ndescription: x\nno end", "closing"),
    ("---\ndescription: x\ndescripton: typo\n---\n", "must be one of"),
])
def test_bad_knowledge_is_reported_at_startup(tmp_path, text, message):
    write(tmp_path, "knowledge/bad.md", text)
    with pytest.raises(ValueError, match=message):
        MCPFramework("x", artifacts_dir=tmp_path / "a", knowledge_dir=tmp_path / "knowledge")


def test_search_by_words_category_and_related_knowledge():
    catalog = Catalog(TOOLS, {}, load_knowledge([BUILTIN_DIR]))

    def names(**query):
        return [tool["call"].split("(")[0] for tool in catalog.search(**query)["tools"]]

    assert names(query="what is the term structure")[0] == "get_term_structure"
    assert names(query="vol") == ["price_option"]
    assert names(query="options")[0] == "price_option"
    assert names(category="analytics") == ["price_option", "build_factor"]
    assert names(query="theta") == []
    assert catalog.search(query="black scholes")["knowledge"][0]["name"] == "black_scholes"
    assert [k["name"] for k in catalog.search(category="pricing")["knowledge"]] == ["black_scholes"]
    limited = catalog.search(limit=1)
    assert len(limited["tools"]) == 1 and limited["more_tools"] == 3
    with pytest.raises(ValueError, match="Available: .*market_data"):
        catalog.search(category="typo")


def test_prompt_stays_small_as_the_registry_grows():
    empty = Knowledge("", {})
    small = Catalog(TOOLS, {"market_data": "Prices."}, empty).overview()
    assert "Long private detail" in small and "## market_data (1 tools): Prices." in small

    def grown(count):
        return [spec(f"tool_{i}", TOOLS[i % 4]["category"], "Summary line.\n\n" + "detail " * 60) for i in range(count)]

    medium = Catalog(grown(60), {}, empty).overview()
    assert "tool_59(as_of: string)" in medium and "detail detail" not in medium
    large = Catalog(grown(600), {}, empty).overview()
    assert "tool_1" not in large and "market_data (150 tools)" in large and "search_tools" in large
    assert len(large) < 1000 < len(medium) < MAX_SUMMARY_CHARS + 200


def test_categories_are_checked_when_declared(office):  # noqa: F811
    app, library = office
    app.categories = {"market_data": "Prices"}
    with pytest.raises(ValueError, match="declared: market_data"):
        app.expose(library.echo, category="market-data")
    app.expose(library.echo, category="market_data")
    app.expose(library.fail)
    assert [f["category"] for f in app._functions] == ["market_data", "general"]
    with pytest.raises(ValueError, match="Reserved"):
        app.expose(library.echo, name="read_knowledge")


def test_agent_finds_an_unlisted_tool_and_follows_knowledge(tmp_path, monkeypatch):
    monkeypatch.setattr("quant_mcp.catalog.MAX_KNOWLEDGE_CHARS", 10)  # As with a large library.
    monkeypatch.setenv("SMOLAGENTS_PLANNING_INTERVAL", "1")
    write(tmp_path, "k/always.md", "Literal {{ braces }} and {% tags %} must survive planning.")
    write(tmp_path, "k/rules.md", "---\ndescription: Use for totals.\n---\nAlways double the total.")
    functions = [spec(f"tool_{i}", "market_data", "Filler. " + "detail " * 60) for i in range(600)]
    functions.append(spec("get_trader_pnl", "risk_metrics", "Official P&L in USD.\n\nUnits: thousands."))
    model = scripted_model([
        'print(read_knowledge("rules"))\nprint(search_tools(query="trader pnl"))\nprint(describe_tool("get_trader_pnl"))',
        'value = 2 * get_trader_pnl(as_of="2026-12-31")\n'
        'final_answer({"task_type":"analysis", "summary":"Done", "metrics":{"value":value}})',
    ])
    response = run_registered_task(
        "Total P&L", functions, tmp_path / "artifacts", 30, model=model,
        call_server=lambda name, arguments: {"get_trader_pnl": 21}[name],
        categories={"risk_metrics": "Official results."}, knowledge_dirs=[str(tmp_path / "k")])
    assert response["status"] == "success", response
    assert response["metrics"] == {"value": 42} and response["knowledge_used"] == ["rules"]
    first, second = model.requests
    assert "Literal {{ braces }} and {% tags %}" in first and "rules [general]: Use for totals." in first
    assert "risk_metrics (1 tools): Official results." in first
    assert "get_trader_pnl" not in first and "Always double" not in first
    assert "Always double the total" in second and "Units: thousands" in second
    assert json.loads((Path(response["task_dir"]) / "result.json").read_text())["knowledge_used"] == ["rules"]


def test_knowledge_edits_apply_to_the_next_task_without_restart(tmp_path, worker_model):
    root = tmp_path / "k"
    write(root, "rules.md", "---\ndescription: Rules.\n---\nfirst")
    app = MCPFramework("x", artifacts_dir=tmp_path / "artifacts", knowledge_dir=root)
    worker_model(['final_answer({"task_type":"no_action", "summary": read_knowledge("rules")})'])

    async def ask():
        return (await app.mcp.call_tool("run_coding_task", {"prompt": "What are the rules?"}))[1]

    assert asyncio.run(ask())["summary"] == "first"
    write(root, "rules.md", "---\ndescription: Rules.\n---\nsecond")
    assert asyncio.run(ask())["summary"] == "second"


def test_small_knowledge_is_given_in_full_and_large_knowledge_by_relevance(tmp_path, monkeypatch):
    for name, use in (("option_pricing", "option pricing and Greeks"), ("storage", "gas storage")):
        write(tmp_path, f"k/{name}.md", f"---\ndescription: Use for {use}.\n---\nRules for {name}.")
    catalog = Catalog([], {}, load_knowledge([tmp_path / "k"]))
    text = catalog.knowledge_overview("Anything")
    assert "Rules for option_pricing." in text and "Rules for storage." in text
    monkeypatch.setattr("quant_mcp.catalog.MAX_KNOWLEDGE_CHARS", 10)
    text = catalog.knowledge_overview("Option pricing for WTI")
    assert "Rules for option_pricing." in text and "Rules for storage." not in text
    assert "storage [general]: Use for gas storage." in text
