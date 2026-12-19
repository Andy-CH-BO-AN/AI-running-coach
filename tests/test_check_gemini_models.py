"""Contract: the model watch proposes only new, affordable Gemini text models,
and swapping one in keeps the coach chain at the newest three models."""

import json

import pytest

from src.scripts import check_gemini_models as watch


def _section(title, model_id, paid_input):
    return f"""
## {title} {{#{model_id}}}

*[`{model_id}`](/docs/models/{model_id})*

<table>
<tr>
<th>

Input price

</th>
<th>

Free

</th>
<th>

{paid_input}

</th>
</tr>
</table>
"""


PAGE = "# Gemini Developer API pricing\n" + "".join([
    _section("Gemini Xenon", "gemini-5-xenon", "$1.80"),
    _section("Gemini Argon", "gemini-5-argon", "$3.00"),
    _section("Gemini Krypton", "gemini-5-krypton", "$1.00 through May 1. $2.50 starting June 1."),
    _section("Gemini Radon Flash", "gemini-5-radon-flash", "$0.50 (text) $1.00 (audio)"),
    _section("Gemini Live 5", "gemini-live-5", "$0.75 (text) $3.00 or $0.005/min (audio)"),
    _section("Gemini 5 TTS", "gemini-5-tts", "$0.50 (text)"),
    _section("Gemini 5 Image", "gemini-5-flash-image", "$0.50 (text/image)"),
    _section("Gemini Helium", "gemini-helium", "$1.50"),
    _section("Gemini Pro Preview", "gemini-5-pro-preview", "$2.00, prompts <= 200k tokens $4.00, prompts > 200k tokens"),
])

COACH_SOURCE = '''MODEL_FALLBACKS = (
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
)
MAX_RETRIES_PER_MODEL = 3
VERTEX_GLOBAL_MODELS = ("gemini-helium", "gemini-4-hydrogen")
'''


def _prices():
    return {m.model_id: m.input_price for m in watch.parse_pricing(PAGE)}


def test_parse_counts_the_highest_text_rate_and_ignores_per_minute_rates():
    prices = _prices()
    assert prices["gemini-5-xenon"] == 1.80
    assert prices["gemini-5-krypton"] == 2.50
    assert prices["gemini-5-radon-flash"] == 1.00
    assert prices["gemini-live-5"] == 3.00
    assert prices["gemini-5-pro-preview"] == 4.00


@pytest.mark.parametrize("model_id", ["gemini-live-5", "gemini-5-tts", "gemini-5-flash-image"])
def test_non_text_models_are_not_candidates(model_id):
    assert not watch.is_text_model(model_id)


@pytest.mark.parametrize("model_id", ["gemini-5-flash-lite", "gemini-5-pro-preview", "gemini-5-xenon"])
def test_lite_and_preview_text_models_are_candidates(model_id):
    assert watch.is_text_model(model_id)


def test_unsafe_model_ids_are_rejected():
    assert not watch.is_text_model("gemini-5$(whoami)")
    assert not watch.is_text_model("gemini-5 xenon")


def test_candidates_are_new_affordable_text_models_most_expensive_first():
    candidates = watch.find_candidates(
        watch.parse_pricing(PAGE),
        known={"gemini-5-radon-flash"},
        current_chain=("gemini-helium",),
        max_input_price=2.0,
    )
    assert [m.model_id for m in candidates] == ["gemini-5-xenon"]


def test_no_candidates_when_everything_is_known():
    priced = watch.parse_pricing(PAGE)
    known = {m.model_id for m in priced}
    assert watch.find_candidates(priced, known, (), 2.0) == []


def test_promote_puts_new_model_first_and_drops_the_oldest():
    updated, old_chain, new_chain = watch.promote_model(COACH_SOURCE, "gemini-5-xenon")

    assert old_chain == ("gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash")
    assert new_chain == ("gemini-5-xenon", "gemini-helium", "gemini-4-hydrogen")
    namespace = {}
    exec(updated, namespace)
    assert namespace["MODEL_FALLBACKS"] == new_chain
    assert namespace["VERTEX_GLOBAL_MODELS"] == ("gemini-5-xenon", "gemini-helium", "gemini-4-hydrogen")
    assert namespace["MAX_RETRIES_PER_MODEL"] == 3


def test_promote_works_on_the_real_coach_module():
    source = watch.COACH_PATH.read_text(encoding="utf-8")
    updated, _, new_chain = watch.promote_model(source, "gemini-9-test")
    assert watch.read_chain(updated) == new_chain
    assert new_chain[0] == "gemini-9-test" and len(new_chain) <= 3
    compile(updated, "coach.py", "exec")


def test_readme_chain_is_rewritten():
    readme = "依序使用 `gemini-helium` → `gemini-4-hydrogen` → `gemini-3.8-flash`。"
    updated = watch.update_readme(
        readme,
        ("gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"),
        ("gemini-5-xenon", "gemini-helium", "gemini-4-hydrogen"),
    )
    assert updated == "依序使用 `gemini-5-xenon` → `gemini-helium` → `gemini-4-hydrogen`。"


def test_apply_writes_files_and_github_outputs(tmp_path, monkeypatch):
    pricing = tmp_path / "pricing.md"
    pricing.write_text(PAGE, encoding="utf-8")
    coach_path = tmp_path / "coach.py"
    coach_path.write_text(COACH_SOURCE, encoding="utf-8")
    readme = tmp_path / "README.md"
    readme.write_text("`gemini-helium` → `gemini-4-hydrogen` → `gemini-3.8-flash`", encoding="utf-8")
    known = tmp_path / "known.json"
    known.write_text(json.dumps(["gemini-5-radon-flash"]), encoding="utf-8")
    output = tmp_path / "out.txt"
    monkeypatch.setattr(watch, "COACH_PATH", coach_path)
    monkeypatch.setattr(watch, "README_PATH", readme)
    monkeypatch.setattr(watch, "KNOWN_MODELS_PATH", known)

    assert watch.main(["--pricing-file", str(pricing), "--apply", "--github-output", str(output)]) == 0

    assert "model=gemini-5-xenon" in output.read_text(encoding="utf-8").splitlines()
    assert watch.read_chain(coach_path.read_text(encoding="utf-8"))[0] == "gemini-5-xenon"
    assert readme.read_text(encoding="utf-8").startswith("`gemini-5-xenon`")
    assert "gemini-5-xenon" in json.loads(known.read_text(encoding="utf-8"))

    # Once merged, the next run proposes nothing.
    output.write_text("", encoding="utf-8")
    assert watch.main(["--pricing-file", str(pricing), "--github-output", str(output)]) == 0
    assert output.read_text(encoding="utf-8").strip() == "model="


def test_unparseable_page_fails(tmp_path):
    page = tmp_path / "pricing.md"
    page.write_text("<html>Something changed</html>", encoding="utf-8")
    assert watch.main(["--pricing-file", str(page)]) == 1
