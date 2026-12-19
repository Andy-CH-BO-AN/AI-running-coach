"""Contract: the model watch proposes only Gemini text models released after the
current primary at an affordable price, keeps the coach chain at the newest
three models, and flags chain models that are retired or retiring soon."""

from datetime import date

import pytest

from src.scripts import check_gemini_models as watch

TODAY = date(2027, 1, 10)


def _price_section(model_id, paid_input):
    return f"""
## {model_id} {{#{model_id}}}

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


PRICING = "# Gemini Developer API pricing\n" + "".join([
    _price_section("gemini-5-xenon", "$1.80"),
    _price_section("gemini-5-argon", "$3.00"),
    _price_section("gemini-5-krypton", "$1.00 through May 1. $2.50 starting June 1."),
    _price_section("gemini-5-radon-flash", "$0.50 (text) $1.00 (audio)"),
    _price_section("gemini-live-5", "$0.75 (text) $3.00 or $0.005/min (audio)"),
    _price_section("gemini-5-tts", "$0.50 (text)"),
    _price_section("gemini-helium", "$1.50"),
    _price_section("gemini-4-hydrogen", "$1.50"),
    _price_section("gemini-3.8-flash", "$1.50"),
    _price_section("gemini-3.5-flash-lite", "$0.30"),
    _price_section("gemini-5-pro-preview", "$2.00, prompts <= 200k tokens $4.00, prompts > 200k tokens"),
])


def _row(model_id, released, retirement=""):
    return f"""<tr>
    <td><a href="/x"><code translate="no" dir="ltr">{model_id}</code></a></td>
    <td>{released}</td>
    <td>
        {retirement}
    </td>
    <td></td>
  </tr>"""


def _table(rows, last_header="Replacement model ID"):
    header = (
        "<tr><th>Model ID</th><th>Release date</th><th>Retirement date</th>"
        f"<th>{last_header}</th></tr>"
    )
    return f"<table>{header}{''.join(rows)}</table>"


XENON_ROW = _row("gemini-5-xenon", "January 5, 2027", "No retirement date announced")

VERSIONS = "<html>" + "".join([
    _table([
        _row("gemini-3.8-flash", "September 2, 2026", "September 2, 2027 or later"),
        _row("gemini-3.5-flash-lite", "July 21, 2026", "July 21, 2027 or later"),
        _row("gemini-live-5", "January 2, 2027", "January 2, 2028 or later"),
    ]),
    _table([
        XENON_ROW,
        _row("gemini-5-radon-flash", "January 3, 2027", "No retirement date announced"),
        _row("gemini-5-argon", "January 6, 2027", "No retirement date announced"),
        _row("gemini-5-tts", "January 6, 2027", "No retirement date announced"),
        _row("gemini-helium", "December 18, 2026", "No retirement date announced"),
        _row("gemini-4-hydrogen", "November 12, 2026", "No retirement date announced"),
    ]),
    _table([
        _row("gemini-2.0-flash", "February 5, 2025", "June 1, 2026"),
    ], last_header="Recommended upgrade"),
]) + "</html>"

CHAIN = ("gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash")

COACH_SOURCE = '''MODEL_FALLBACKS = (
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
)
MAX_RETRIES_PER_MODEL = 3
VERTEX_GLOBAL_MODELS = ("gemini-helium", "gemini-4-hydrogen")
'''


def _candidates(chain=CHAIN, versions_html=VERSIONS, max_price=2.0, today=TODAY):
    return watch.find_candidates(
        watch.parse_versions(versions_html), watch.parse_pricing(PRICING), chain, max_price, today
    )


def test_parse_pricing_counts_the_highest_text_rate_and_ignores_per_minute_rates():
    prices = {m.model_id: m.input_price for m in watch.parse_pricing(PRICING)}
    assert prices["gemini-5-xenon"] == 1.80
    assert prices["gemini-5-krypton"] == 2.50
    assert prices["gemini-5-radon-flash"] == 1.00
    assert prices["gemini-live-5"] == 3.00
    assert prices["gemini-5-pro-preview"] == 4.00


def test_parse_versions_reads_dates_and_marks_the_retired_table():
    versions = watch.parse_versions(VERSIONS)
    assert versions["gemini-helium"].release_date == date(2026, 12, 18)
    assert versions["gemini-helium"].retirement_date is None
    assert versions["gemini-3.8-flash"].retirement_date == date(2027, 9, 2)
    assert versions["gemini-2.0-flash"].retired
    assert not versions["gemini-3.8-flash"].retired


@pytest.mark.parametrize(
    "model_id",
    ["gemini-live-5", "gemini-5-tts", "gemini-5-flash-image", "gemini-4-neon-cyber-permissive"],
)
def test_non_text_models_are_not_candidates(model_id):
    assert not watch.is_text_model(model_id)


@pytest.mark.parametrize("model_id", ["gemini-5-flash-lite", "gemini-5-pro-preview", "gemini-5-xenon"])
def test_lite_and_preview_text_models_are_candidates(model_id):
    assert watch.is_text_model(model_id)


def test_unsafe_model_ids_are_rejected():
    assert not watch.is_text_model("gemini-5$(whoami)")
    assert not watch.is_text_model("gemini-5 xenon")


def test_candidates_are_newer_than_primary_affordable_text_models_newest_first():
    # argon is newest but too expensive; tts is not a text model; flash-lite is older.
    assert [c.model_id for c in _candidates()] == ["gemini-5-xenon", "gemini-5-radon-flash"]


def test_already_proposed_models_are_skipped_so_the_next_candidate_is_chosen(tmp_path, monkeypatch):
    coach_path = tmp_path / "coach.py"
    coach_path.write_text(COACH_SOURCE, encoding="utf-8")
    monkeypatch.setattr(watch, "COACH_PATH", coach_path)

    code, outputs = _run(tmp_path, "--skip-models", "gemini-5-xenon,gemini-helium")

    assert code == 0
    assert outputs["model"] == "gemini-5-radon-flash"


def test_no_candidates_when_nothing_is_newer_than_the_primary():
    assert _candidates(chain=("gemini-5-argon", "gemini-helium")) == []


def test_models_missing_from_pricing_are_not_candidates():
    versions_html = VERSIONS.replace(
        "</html>", _table([_row("gemini-5-unpriced", "January 9, 2027")]) + "</html>"
    )
    assert "gemini-5-unpriced" not in [c.model_id for c in _candidates(versions_html=versions_html)]


def test_models_past_their_retirement_date_are_not_candidates():
    versions_html = VERSIONS.replace(
        XENON_ROW, _row("gemini-5-xenon", "January 5, 2027", "January 8, 2027")
    )
    assert "gemini-5-xenon" not in [c.model_id for c in _candidates(versions_html=versions_html)]


def test_unknown_primary_release_date_is_an_error():
    with pytest.raises(ValueError):
        _candidates(chain=("gemini-unlisted",))


def test_retirement_warnings_flag_retired_unlisted_and_soon_retiring_models():
    versions = watch.parse_versions(VERSIONS)
    chain = ("gemini-helium", "gemini-3.8-flash", "gemini-2.0-flash", "gemini-unlisted")

    assert watch.retirement_warnings(versions, chain, date(2027, 8, 10), 30) == [
        "gemini-3.8-flash retires on 2027-09-02",
        "gemini-2.0-flash is retired",
        "gemini-unlisted is not listed on the model versions page",
    ]
    assert watch.retirement_warnings(versions, CHAIN, TODAY, 30) == []


def test_promote_puts_new_model_first_and_drops_the_oldest():
    updated, old_chain, new_chain = watch.promote_model(COACH_SOURCE, "gemini-5-xenon")

    assert old_chain == CHAIN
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
    updated = watch.update_readme(readme, CHAIN, ("gemini-5-xenon", "gemini-helium", "gemini-4-hydrogen"))
    assert updated == "依序使用 `gemini-5-xenon` → `gemini-helium` → `gemini-4-hydrogen`。"


def _run(tmp_path, *extra):
    pricing = tmp_path / "pricing.md"
    pricing.write_text(PRICING, encoding="utf-8")
    versions = tmp_path / "versions.html"
    versions.write_text(VERSIONS, encoding="utf-8")
    output = tmp_path / "out.txt"
    output.write_text("", encoding="utf-8")
    code = watch.main([
        "--pricing-file", str(pricing), "--versions-file", str(versions),
        "--today", TODAY.isoformat(), "--github-output", str(output), *extra,
    ])
    lines = output.read_text(encoding="utf-8").splitlines()
    return code, dict(line.split("=", 1) for line in lines)


def test_apply_writes_files_and_github_outputs(tmp_path, monkeypatch):
    coach_path = tmp_path / "coach.py"
    coach_path.write_text(COACH_SOURCE, encoding="utf-8")
    readme = tmp_path / "README.md"
    readme.write_text("`gemini-helium` → `gemini-4-hydrogen` → `gemini-3.8-flash`", encoding="utf-8")
    monkeypatch.setattr(watch, "COACH_PATH", coach_path)
    monkeypatch.setattr(watch, "README_PATH", readme)

    code, outputs = _run(tmp_path, "--apply")

    assert code == 0
    assert outputs["model"] == "gemini-5-xenon"
    assert outputs["released"] == "2027-01-05"
    assert outputs["retiring"] == ""
    assert watch.read_chain(coach_path.read_text(encoding="utf-8"))[0] == "gemini-5-xenon"
    assert readme.read_text(encoding="utf-8").startswith("`gemini-5-xenon`")

    # Once merged, the new primary is the newest affordable model: nothing to propose.
    code, outputs = _run(tmp_path)
    assert code == 0 and outputs["model"] == ""


def test_retiring_chain_model_is_reported_in_outputs(tmp_path, monkeypatch):
    coach_path = tmp_path / "coach.py"
    coach_path.write_text(
        COACH_SOURCE.replace('"gemini-3.8-flash"', '"gemini-2.0-flash"'), encoding="utf-8"
    )
    monkeypatch.setattr(watch, "COACH_PATH", coach_path)

    code, outputs = _run(tmp_path)

    assert code == 0
    assert outputs["retiring"] == "gemini-2.0-flash is retired"


def test_unparseable_page_fails(tmp_path):
    page = tmp_path / "page.html"
    page.write_text("<html>Something changed</html>", encoding="utf-8")
    assert watch.main(["--pricing-file", str(page), "--versions-file", str(page)]) == 1
