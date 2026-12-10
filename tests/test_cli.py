"""Terminal tools that explain the agent: `insights` (business logic for one retailer) and `chat --trace`."""
from app import cli


def test_insights_shows_suggestions_cross_sell_and_substitutes(world, capsys):
    cli.show_insights(world, "R003")
    out = capsys.readouterr().out
    assert "R003 Friends Provisions" in out and "Call now: yes" in out
    assert "Saffola Oats 1 kg" in out and "shelf is probably empty" in out  # a reorder line with its reason
    assert "Cross-sell (one per call): Livon Serum 50 ml" in out


def test_insights_explains_a_blocked_retailer(world, capsys):
    cli.show_insights(world, "R001")
    assert "Call now: no, Do-not-call" in capsys.readouterr().out


def test_trace_prints_each_tool_and_what_the_code_answered(capsys):
    cli._show_tools([{"tool": "add_or_update_item", "args": {"sku_id": "P006", "quantity_value": 20, "raw_text": ""},
                      "result": {"ok": False, "error": "STOCK_EXCEEDED"}}])
    assert capsys.readouterr().out.strip() == "[tool] add_or_update_item(sku_id=P006, quantity_value=20) -> STOCK_EXCEEDED"
