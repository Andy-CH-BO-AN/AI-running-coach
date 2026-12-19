"""Find newly priced Gemini text models and swap one in as the primary coach model.

The Gemini models API does not expose prices, so this reads the public pricing
page (Markdown export). A model is a candidate when:

- its ID is a general text model (not Live, TTS, image, embedding, ...),
- the highest paid-tier input price on the page is <= ``--max-input-price`` USD
  per 1M tokens (time-limited promos and long-context tiers count at their
  highest listed price), and
- the ID is not already in ``known_gemini_models.json`` or ``MODEL_FALLBACKS``.

With ``--apply`` the chosen model becomes the primary model, the chain is kept
at the newest three models (the last one is dropped), and every model ID on the
page is recorded as known so later runs do not propose it again once the change
is merged.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

PRICING_URL = "https://ai.google.dev/gemini-api/docs/pricing.md.txt"
COACH_PATH = Path("src/agents/coach.py")
KNOWN_MODELS_PATH = Path("src/agents/known_gemini_models.json")
README_PATH = Path("README.md")
MAX_FALLBACK_MODELS = 3
DEFAULT_MAX_INPUT_PRICE = 2.0

# Model IDs containing any of these are not general text-generation models
# (speech, image, video, music, embedding or other special-purpose models).
EXCLUDED_ID_PARTS = (
    "live", "tts", "transcribe", "audio", "translate", "image", "banana",
    "imagen", "veo", "omni", "lyria", "genie", "embedding", "robotics",
    "decision", "computer-use",
)

_SECTION_SPLIT = re.compile(r"^## ", re.M)
_MODEL_ID = re.compile(r"^\*\[`([^`]+)`\]", re.M)
_INPUT_PRICE_CELL = re.compile(
    r"Input price\s*</t[hd]>\s*<t[hd]>.*?</t[hd]>\s*<t[hd]>(.*?)</t[hd]>", re.S
)
# A dollar amount that is not a per-minute audio/video rate.
_DOLLAR = re.compile(r"\$(\d+(?:\.\d+)?)(?![\d.]|\s*/\s*min)")


@dataclass(frozen=True)
class PricedModel:
    model_id: str
    input_price: float | None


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


def is_text_model(model_id: str) -> bool:
    lowered = model_id.lower()
    # The ID ends up in a branch name and PR title, so accept plain IDs only.
    if not re.fullmatch(r"gemini-[a-z0-9][a-z0-9.\-]*", lowered):
        return False
    return not any(
        part in lowered for part in EXCLUDED_ID_PARTS
    )


def find_candidates(
    priced: list[PricedModel],
    known: set[str],
    current_chain: tuple[str, ...],
    max_input_price: float,
) -> list[PricedModel]:
    """Eligible new models, best first: highest price, then page order (newest first)."""
    eligible = [
        m for m in priced
        if m.model_id not in known
        and m.model_id not in current_chain
        and m.input_price is not None
        and m.input_price <= max_input_price
        and is_text_model(m.model_id)
    ]
    order = {m.model_id: i for i, m in enumerate(eligible)}
    return sorted(eligible, key=lambda m: (-m.input_price, order[m.model_id]))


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


def fetch_pricing(url: str = PRICING_URL) -> str:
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
    parser.add_argument("--pricing-file", help="Read pricing Markdown from a file instead of the web.")
    parser.add_argument("--apply", action="store_true",
                        help="Edit coach.py, README.md and the known-model list.")
    parser.add_argument("--seed", action="store_true",
                        help="Record every model on the page as known without changing the chain.")
    parser.add_argument("--github-output", help="Append key=value results to this file.")
    parser.add_argument("--smoke-test", metavar="MODEL", help="Call MODEL once and exit.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.smoke_test:
        smoke_test(args.smoke_test)
        return 0

    markdown = Path(args.pricing_file).read_text(encoding="utf-8") if args.pricing_file else fetch_pricing()
    priced = parse_pricing(markdown)
    if not priced:
        print("No models parsed from the pricing page; its format may have changed.", file=sys.stderr)
        return 1

    known = set(json.loads(KNOWN_MODELS_PATH.read_text(encoding="utf-8"))) if KNOWN_MODELS_PATH.exists() else set()
    page_ids = {m.model_id for m in priced}
    if args.seed:
        KNOWN_MODELS_PATH.write_text(json.dumps(sorted(known | page_ids), indent=2) + "\n", encoding="utf-8")
        print(f"Recorded {len(page_ids)} models as known.")
        return 0

    coach_source = COACH_PATH.read_text(encoding="utf-8")
    candidates = find_candidates(priced, known, read_chain(coach_source), args.max_input_price)
    if not candidates:
        print(f"No new Gemini text model with input <= ${args.max_input_price:.2f}/1M tokens.")
        _write_outputs(args.github_output, {"model": ""})
        return 0

    chosen = candidates[0]
    others = ", ".join(f"{m.model_id} (${m.input_price:.2f})" for m in candidates[1:])
    outputs = {"model": chosen.model_id, "price": f"{chosen.input_price:.2f}", "others": others}

    if args.apply:
        updated, old_chain, new_chain = promote_model(coach_source, chosen.model_id)
        COACH_PATH.write_text(updated, encoding="utf-8")
        README_PATH.write_text(
            update_readme(README_PATH.read_text(encoding="utf-8"), old_chain, new_chain),
            encoding="utf-8",
        )
        KNOWN_MODELS_PATH.write_text(json.dumps(sorted(known | page_ids), indent=2) + "\n", encoding="utf-8")
        outputs["old_chain"] = " → ".join(old_chain)
        outputs["new_chain"] = " → ".join(new_chain)

    _write_outputs(args.github_output, outputs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
