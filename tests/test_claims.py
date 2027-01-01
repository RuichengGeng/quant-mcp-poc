import pytest

from quant_mcp.claims import invented_numbers

COMPUTE = "price = price_option(strike=75)\n"


@pytest.mark.parametrize("ending, expected", [
    ('final_answer({"summary": "We receive USD 1,544,750 at strike 75"})', ["1,544,750"]),
    ('text = "We receive USD 1,544,750 at strike 75"\nfinal_answer({"summary": text})', ["1,544,750"]),
    ('final_answer({"summary": f"We receive USD {price:,.2f} at strike 75"})', []),
])
def test_numbers_typed_before_the_result_is_known_are_found(ending, expected):
    summary = "We receive USD 1,544,750 at strike 75"
    if not expected:
        summary = "We receive USD 635,364.26 at strike 75"
    assert invented_numbers(COMPUTE + ending, summary, "Price it at strike 75", True) == expected


@pytest.mark.parametrize("typed", ["68.84", "32%", "1.54 million", "20 lots", "VaR -72,261"])
def test_rounded_and_rescaled_numbers_the_agent_has_seen_are_fine(typed):
    seen = "price 68.843002, vol 0.32, premium 1544750.2, lots 20, var -72260.97"
    assert invented_numbers(COMPUTE + f"final_answer({{'summary': '{typed}'}})", typed, seen, True) == []


def test_an_answer_written_after_seeing_the_results_may_reason_in_words():
    code = "final_answer({'summary': 'About 80% of the limit'})"
    assert invented_numbers(code, "About 80% of the limit", "", False) == []
