import pytest

from quant_mcp.agent.model import build_model


@pytest.fixture
def model_options(monkeypatch):
    options = {}

    def factory(**kwargs):
        options.update(kwargs)
        return options

    monkeypatch.setattr("smolagents.OpenAIModel", factory)
    return options


def test_generic_settings_override_provider_defaults(model_options, monkeypatch):
    monkeypatch.setenv("SMOLAGENTS_API_KEY", "generic-test-key")
    monkeypatch.setenv("SMOLAGENTS_API_BASE", "https://office.invalid/v1")
    monkeypatch.setenv("SMOLAGENTS_MODEL_ID", "office-model")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "provider-test-key")
    assert build_model(20) is model_options
    assert model_options == {
        "model_id": "office-model", "api_base": "https://office.invalid/v1",
        "api_key": "generic-test-key", "client_kwargs": {"timeout": 20, "max_retries": 1},
    }


def test_provider_settings_and_timeout_cap(model_options, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "provider-test-key")
    monkeypatch.setenv("DEEPSEEK_THINKING", "enabled")
    monkeypatch.setenv("SMOLAGENTS_MODEL_TIMEOUT_SECONDS", "5")
    build_model(30)
    assert model_options["api_key"] == "provider-test-key"
    assert model_options["extra_body"] == {"thinking": {"type": "enabled"}}
    assert model_options["client_kwargs"]["timeout"] == 5


def test_missing_credentials_fail_before_model_initialization(model_options):
    with pytest.raises(ValueError, match="API_KEY"):
        build_model(30)
    assert model_options == {}


def test_invalid_thinking_setting(model_options, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("DEEPSEEK_THINKING", "invalid")
    with pytest.raises(ValueError, match="enabled or disabled"):
        build_model(30)
    assert model_options == {}


def test_model_call_cannot_use_up_the_remaining_time(monkeypatch):
    from types import SimpleNamespace
    from quant_mcp.agent.model import limit_model_call

    monkeypatch.setenv("SMOLAGENTS_MODEL_TIMEOUT_SECONDS", "40")
    model = SimpleNamespace(kwargs={})
    limits = []
    for left in (300, 30, 0.5):
        limit_model_call(model, left)
        limits.append(model.kwargs["timeout"])
    assert limits == [40, 15, 1]


def test_code_in_tool_call_markup_is_unwrapped_only_when_it_is_clearly_code():
    from quant_mcp.agent.model import unwrap_code

    open_, close = "<｜｜DSML｜｜ ", "</｜｜DSML｜｜ "
    def wrap(*codes):
        return f"{open_}calls>\n{open_}invoke name=\"code\">\n" + "".join(
            f'{open_}parameter name="code" string="true">{code}{close}parameter>\n' for code in codes) + f"{close}invoke>"

    code = 'x = add(a=1, b=2)\nprint("a < b", x)'
    assert unwrap_code(wrap(code)) == f"<code>\n{code}\n</code>"
    for unchanged in ("<code>\nx = 1\n</code>", wrap("x = 1", "y = 2"), wrap("not python at all"), wrap("hello"),
                      wrap(""), "Plain text", None):
        assert unwrap_code(unchanged) == unchanged
