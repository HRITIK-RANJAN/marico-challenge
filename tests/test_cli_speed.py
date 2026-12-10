"""`python -m app.cli speed`: picks the fastest model whose answers are also correct. Offline, scripted models."""
from app import cli, config
from tests.fakes import ScriptedLLM, reply, tool


def scripted(correct: bool, masculine: bool = False):
    who = "मैं Marico की AI सहायक Priya बोल " + ("रहा हूँ।" if masculine else "रही हूँ।")
    verify = reply("धन्यवाद सुप्रिया जी, क्या दो मिनट हैं?", tool("verify_identity", is_correct_party=True, owner_name="सुप्रिया"))
    qty = 12 if correct else 21
    add = reply("Parachute Coconut Oil 500 ml, 12 पीस लिख लिया।",
                tool("add_or_update_item", sku_id="P001", quantity_value=qty, quantity_unit="selling_unit",
                     raw_text="500 ml के 12 पीस", retailer_confirmed_large_qty=False))
    return ScriptedLLM([reply(who), verify, reply("जी।"), add, reply("जी।")])


def test_the_wrong_model_fails_and_the_correct_one_is_recommended(monkeypatch, capsys):
    monkeypatch.setattr(config, "SCRIPTED_GREETING", True)
    base = scripted(True)  # the configured adapter: says which models to test
    base.model, base.models = "good-model", ["good-model", "sloppy-model"]
    adapters = iter([base, scripted(True), scripted(False)])  # then one fresh adapter per model tested
    monkeypatch.setattr(cli, "default_llm", lambda: next(adapters))
    cli.speed_test()
    out = capsys.readouterr().out
    assert "good-model" in out and "sloppy-model" in out
    assert "FAIL" in out and "did not add Parachute 500 ml × 12" in out  # fast is not enough: the answer is checked
    assert "Best model: good-model" in out


def test_a_correct_model_with_poor_hindi_is_not_recommended(monkeypatch, capsys):
    monkeypatch.setattr(config, "SCRIPTED_GREETING", True)
    base = scripted(True)
    base.model, base.models = "lite-model", ["lite-model", "full-model"]
    adapters = iter([base, scripted(True, masculine=True), scripted(True)])
    monkeypatch.setattr(cli, "default_llm", lambda: next(adapters))
    cli.speed_test()
    out = capsys.readouterr().out
    assert "WEAK" in out and 'masculine "रहा हूँ"' in out  # the slip seen in a real Flash-Lite call
    assert "Best model: full-model" in out
