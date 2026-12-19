"""Find new affordable Gemini text models and swap one in as the primary coach model.

Two public pages are read:

- Vertex AI model versions (release and retirement dates of GA models on the
  platform the coach calls). The HTML page is used because its Markdown export
  lags behind new releases.
- Gemini API pricing (Markdown export), since no API exposes prices.

A model is a candidate when it is listed (not retired) on the versions page,
was released after the current primary model, is a general text model (not
Live, TTS, image, embedding, ...), and its highest paid-tier input price is
<= ``--max-input-price`` USD per 1M tokens (time-limited promos and
long-context tiers count at their highest listed price).

With ``--apply`` the newest candidate becomes the primary model and the chain is
kept at the newest three models (the last one is dropped).

Independently, models in the chain that are retired, missing from the versions
page, or due to retire within ``--retirement-warning-days`` are reported.
"""

from __future__ import annotations

import argparse
import html
import re
import sys
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PRICING_URL = "https://ai.google.dev/gemini-api/docs/pricing.md.txt"
VERSIONS_URL = "https://docs.cloud.google.com/gemini/platform/models/model-versions?hl=en"
COACH_PATH = Path("src/agents/coach.py")
README_PATH = Path("README.md")
MAX_FALLBACK_MODELS = 3
DEFAULT_MAX_INPUT_PRICE = 2.0
DEFAULT_RETIREMENT_WARNING_DAYS = 30

# Model IDs containing any of these are not general text-generation models
# (speech, image, video, music, embedding or other special-purpose models).
EXCLUDED_ID_PARTS = (
    "live", "tts", "transcribe", "audio", "translate", "image", "banana",
    "imagen", "veo", "omni", "lyria", "genie", "embedding", "robotics",
    "decision", "computer-use", "cyber",
)

_SECTION_SPLIT = re.compile(r"^## ", re.M)
_MODEL_ID = re.compile(r"^\*\[`([^`]+)`\]", re.M)
_INPUT_PRICE_CELL = re.compile(
    r"Input price\s*</t[hd]>\s*<t[hd]>.*?</t[hd]>\s*<t[hd]>(.*?)</t[hd]>", re.S
)
# A dollar amount that is not a per-minute audio/video rate.
_DOLLAR = re.compile(r"\$(\d+(?:\.\d+)?)(?![\d.]|\s*/\s*min)")
_TABLE = re.compile(r"<table.*?</table>", re.S)
_ROW = re.compile(r"<tr.*?</tr>", re.S)
_CELL = re.compile(r"<t[hd][^>]*>(.*?)</t[hd]>", re.S)
_DATE = re.compile(r"[A-Z][a-z]+ \d{1,2}, \d{4}")


@dataclass(frozen=True)
class PricedModel:
    model_id: str
    input_price: float | None


@dataclass(frozen=True)
class ModelVersion:
    model_id: str
    release_date: date | None
    retirement_date: date | None
    retired: bool


@dataclass(frozen=True)
class Candidate:
    model_id: str
    release_date: date
    input_price: float


def parse_pricing(markdown: str) -> list[PricedModel]:
    """Return model IDs in page order with their highest paid input price."""
    models: list[PricedModel] = []
    for section in _SECTION_SPLIT.split(markdown)[1:]:
        ids = _MODEL_ID.findall(section)
        if not ids:
            continue
        cell = _INPUT_PRICE_CELL.search(section)
        amounts = [float(v) for v in _DOLLAR.findall(cell.group(1))] if cell else []
        price = max(amounts) if amounts else None
        for model_id in ids:
            models.append(PricedModel(model_id.strip(), price))
    return models


def _cell_text(cell_html: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", cell_html))).strip()


def _first_date(text: str) -> date | None:
    match = _DATE.search(text)
    return datetime.strptime(match.group(0), "%B %d, %Y").date() if match else None


def parse_versions(page_html: str) -> dict[str, ModelVersion]:
    """Read every model-version table; the "Recommended upgrade" table lists retired models."""
    versions: dict[str, ModelVersion] = {}
    for table in _TABLE.findall(page_html):
        rows = [[_cell_text(c) for c in _CELL.findall(row)] for row in _ROW.findall(table)]
        if not rows or len(rows[0]) < 3 or rows[0][0] != "Model ID":
            continue
        retired = "Recommended upgrade" in rows[0]
        for cells in rows[1:]:
            if len(cells) < 3 or not cells[0]:
                continue
            model_id = cells[0].rstrip("*\\ ")
            versions[model_id] = ModelVersion(
                model_id=model_id,
                release_date=_first_date(cells[1]),
                # "Month D, YYYY or later" is the earliest retirement date; it is
                # still the date to warn about.
                retirement_date=_first_date(cells[2]),
                retired=retired,
            )
    return versions


def is_text_model(model_id: str) -> bool:
    lowered = model_id.lower()
    # The ID ends up in a branch name and PR title, so accept plain IDs only.
    if not re.fullmatch(r"gemini-[a-z0-9][a-z0-9.\-]*", lowered):
        return False
    return not any(part in lowered for part in EXCLUDED_ID_PARTS)


def find_candidates(
    versions: dict[str, ModelVersion],
    priced: list[PricedModel],
    current_chain: tuple[str, ...],
    max_input_price: float,
    today: date,
    skip_models: frozenset[str] = frozenset(),
) -> list[Candidate]:
    """Eligible models released after the primary, newest first, then highest price.

    ``skip_models`` are models already proposed (open or closed PRs).
    """
    primary = versions.get(current_chain[0])
    if primary is None or primary.release_date is None:
        raise ValueError(
            f"Primary model {current_chain[0]} has no release date on the model versions page"
        )
    prices = {m.model_id: m.input_price for m in priced}
    candidates = []
    for version in versions.values():
        price = prices.get(version.model_id)
        if (
            not version.retired
            and not (version.retirement_date and version.retirement_date <= today)
            and version.release_date is not None
            and version.release_date > primary.release_date
            and version.model_id not in current_chain
            and version.model_id not in skip_models
            and is_text_model(version.model_id)
            and price is not None
            and price <= max_input_price
        ):
            candidates.append(Candidate(version.model_id, version.release_date, price))
    return sorted(candidates, key=lambda c: (c.release_date, c.input_price), reverse=True)


def retirement_warnings(
    versions: dict[str, ModelVersion],
    chain: tuple[str, ...],
    today: date,
    warning_days: int,
) -> list[str]:
    """Describe chain models that are retired, unlisted or retiring soon."""
    warnings = []
    for model_id in chain:
        version = versions.get(model_id)
        if version is None:
            warnings.append(f"{model_id} is not listed on the model versions page")
        elif version.retired:
            warnings.append(f"{model_id} is retired")
        elif version.retirement_date and version.retirement_date <= today + timedelta(days=warning_days):
            warnings.append(f"{model_id} retires on {version.retirement_date.isoformat()}")
    return warnings


def _read_tuple(source: str, name: str) -> tuple[str, ...]:
    match = re.search(rf"^{name} = \((.*?)\)", source, re.M | re.S)
    if not match:
        raise ValueError(f"{name} tuple not found in coach module")
    return tuple(re.findall(r'"([^"]+)"', match.group(1)))


def _write_tuple(source: str, name: str, values: tuple[str, ...]) -> str:
    body = "".join(f'    "{value}",\n' for value in values)
    replacement = f"{name} = (\n{body})"
    return re.sub(rf"^{name} = \(.*?\)", lambda _: replacement, source, count=1, flags=re.M | re.S)


def read_chain(coach_source: str) -> tuple[str, ...]:
    return _read_tuple(coach_source, "MODEL_FALLBACKS")


def promote_model(coach_source: str, model_id: str) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Put ``model_id`` first and route it via Vertex global.

    The chain holds the newest three models: the oldest (last) one is dropped.
    """
    old_chain = read_chain(coach_source)
    new_chain = (model_id, *[m for m in old_chain if m != model_id])[:MAX_FALLBACK_MODELS]
    old_global = _read_tuple(coach_source, "VERTEX_GLOBAL_MODELS")
    # New Gemini models ship on the Vertex AI global endpoint first.
    new_global = tuple(m for m in (model_id, *old_global) if m in new_chain)
    updated = _write_tuple(coach_source, "MODEL_FALLBACKS", new_chain)
    updated = _write_tuple(updated, "VERTEX_GLOBAL_MODELS", new_global)
    return updated, old_chain, new_chain


def _chain_text(chain: tuple[str, ...]) -> str:
    return " → ".join(f"`{m}`" for m in chain)


def update_readme(readme: str, old_chain: tuple[str, ...], new_chain: tuple[str, ...]) -> str:
    return readme.replace(_chain_text(old_chain), _chain_text(new_chain))


def fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "gemini-model-watch"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8")


def smoke_test(model_id: str) -> None:
    """Send one real request through the coach request path."""
    from src.agents import coach

    payload = coach._generate_content_with_retries(
        model_id, 'Reply with exactly this JSON object: {"ok": true}'
    )
    print(f"Smoke test response from {model_id}: {payload}")


def _write_outputs(path: str | None, values: dict[str, str]) -> None:
    lines = [f"{key}={value}" for key, value in values.items()]
    print("\n".join(lines))
    if path:
        with open(path, "a", encoding="utf-8") as file_obj:
            file_obj.write("\n".join(lines) + "\n")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-input-price", type=float, default=DEFAULT_MAX_INPUT_PRICE,
                        help="USD per 1M input tokens (paid tier).")
    parser.add_argument("--retirement-warning-days", type=int, default=DEFAULT_RETIREMENT_WARNING_DAYS,
                        help="Warn when a chain model retires within this many days.")
    parser.add_argument("--pricing-file", help="Read pricing Markdown from a file instead of the web.")
    parser.add_argument("--versions-file", help="Read model versions HTML from a file instead of the web.")
    parser.add_argument("--today", type=date.fromisoformat, help="Override today's date (YYYY-MM-DD).")
    parser.add_argument("--skip-models", default="",
                        help="Comma-separated model IDs already proposed in a PR.")
    parser.add_argument("--apply", action="store_true", help="Edit coach.py and README.md.")
    parser.add_argument("--github-output", help="Append key=value results to this file.")
    parser.add_argument("--smoke-test", metavar="MODEL", help="Call MODEL once and exit.")
    return parser.parse_args(argv)


def _read(path: str | None, url: str) -> str:
    return Path(path).read_text(encoding="utf-8") if path else fetch(url)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.smoke_test:
        smoke_test(args.smoke_test)
        return 0

    priced = parse_pricing(_read(args.pricing_file, PRICING_URL))
    versions = parse_versions(_read(args.versions_file, VERSIONS_URL))
    if not priced or not versions:
        print("Could not parse the pricing or model versions page; its format may have changed.",
              file=sys.stderr)
        return 1

    coach_source = COACH_PATH.read_text(encoding="utf-8")
    chain = read_chain(coach_source)
    today = args.today or datetime.now(timezone.utc).date()
    warnings = retirement_warnings(versions, chain, today, args.retirement_warning_days)
    for warning in warnings:
        print(f"Retirement warning: {warning}", file=sys.stderr)
    outputs = {"retiring": "; ".join(warnings), "model": ""}

    try:
        candidates = find_candidates(
            versions, priced, chain, args.max_input_price, today,
            frozenset(m.strip() for m in args.skip_models.split(",") if m.strip()),
        )
    except ValueError as exc:
        print(exc, file=sys.stderr)
        _write_outputs(args.github_output, outputs)
        return 1

    if not candidates:
        print(f"No Gemini text model newer than {chain[0]} with input <= ${args.max_input_price:.2f}/1M tokens.")
        _write_outputs(args.github_output, outputs)
        return 0

    chosen = candidates[0]
    outputs.update({
        "model": chosen.model_id,
        "price": f"{chosen.input_price:.2f}",
        "released": chosen.release_date.isoformat(),
        "others": ", ".join(
            f"{c.model_id} ({c.release_date.isoformat()}, ${c.input_price:.2f})" for c in candidates[1:]
        ),
    })

    if args.apply:
        updated, old_chain, new_chain = promote_model(coach_source, chosen.model_id)
        COACH_PATH.write_text(updated, encoding="utf-8")
        README_PATH.write_text(
            update_readme(README_PATH.read_text(encoding="utf-8"), old_chain, new_chain),
            encoding="utf-8",
        )
        outputs["old_chain"] = " → ".join(old_chain)
        outputs["new_chain"] = " → ".join(new_chain)

    _write_outputs(args.github_output, outputs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
