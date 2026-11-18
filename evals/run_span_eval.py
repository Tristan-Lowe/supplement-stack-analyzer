"""Span verification, measured on real FDA label text.

Two modes:

  recheck   Free. Re-verifies every span the pipeline has ever produced from openFDA
            (stored evidence plus span-failure quarantine) against today's label
            text, with the verifier as it is now. No API call, no database write.

  timing    Free. Checks each curated timing-rule quote against its live label.

  extract   Paid. Fetches the label sections of each drug, de-duplicates them the
            way `ssa ingest` does, runs the production extraction prompt and model,
            and verifies every span. Nothing is written to the database. Prints the
            token cost from the API's own usage numbers.

    python -m evals.run_span_eval recheck
    python -m evals.run_span_eval extract levothyroxine warfarin ... --out evals/span_eval.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests
from sqlalchemy import select

from ssa.config import Settings
from ssa.connectors.openfda import OPENFDA_BASE, fetch_interaction_sections
from ssa.extract.llm import (
    MAX_TOKENS,
    SYSTEM_PROMPT,
    build_prompt,
    build_request_kwargs,
    make_client,
)
from ssa.extract.schema import ExtractionResult
from ssa.extract.verify import span_appears_in
from ssa.pipeline import content_key

# Haiku 4.5 list price, USD per million tokens (input, output).
PRICES = {"claude-haiku-4-5": (1.0, 5.0)}

_WS = re.compile(r"\s+")


def _label_text(source_url: str, cache: dict[str, str | None]) -> str | None:
    if source_url in cache:
        return cache[source_url]
    query = parse_qs(urlparse(source_url).query).get("search", [""])[0]
    text = None
    try:
        response = requests.get(
            f"{OPENFDA_BASE}/drug/label.json", params={"search": query}, timeout=30
        )
        response.raise_for_status()
        results = response.json().get("results", [])
        if results and results[0].get("drug_interactions"):
            text = "\n\n".join(results[0]["drug_interactions"])
    except requests.RequestException:
        text = None
    cache[source_url] = text
    time.sleep(0.25)  # stay well under openFDA's unauthenticated rate limit
    return text


def cmd_recheck(_: argparse.Namespace) -> int:
    from ssa.db import make_engine, make_session_factory
    from ssa.models import Evidence, QuarantinedTriple

    session = make_session_factory(make_engine())()
    cache: dict[str, str | None] = {}
    rows: list[tuple[str, str, str]] = []
    try:
        for ev in session.scalars(select(Evidence).where(Evidence.source == "openfda")):
            rows.append(("stored", ev.source_url, ev.span))
        for q in session.scalars(
            select(QuarantinedTriple).where(QuarantinedTriple.reason == "span_not_found")
        ):
            rows.append(("quarantined", q.detail, q.payload["span"]))
    finally:
        session.close()

    verified = failed = unavailable = 0
    failures = []
    for origin, url, span in rows:
        text = _label_text(url, cache)
        if text is None:
            unavailable += 1
            continue
        if span_appears_in(span, text):
            verified += 1
        else:
            failed += 1
            failures.append({"origin": origin, "url": url, "span": span})

    checked = verified + failed
    print(f"spans: {len(rows)}  checked: {checked}  verified: {verified}  failed: {failed}")
    print(f"label no longer retrievable: {unavailable}")
    for f in failures:
        print(f"  FAIL [{f['origin']}] {f['url']}\n    {f['span'][:200]}")
    return 0 if failed == 0 else 1


def cmd_extract(args: argparse.Namespace) -> int:
    settings = Settings()
    model = settings.extraction_model
    client = make_client(settings)
    report: dict = {"model": model, "drugs": {}, "failures": []}
    total_in = total_out = total_triples = total_verified = 0

    for drug in args.drugs:
        sections = fetch_interaction_sections(drug)
        seen: set[str] = set()
        unique = []
        for section in sections:
            key = content_key(section.text)
            if key not in seen:
                seen.add(key)
                unique.append(section)

        drug_stats = {"sections": len(unique), "triples": 0, "verified": 0}
        for section in unique:
            price_in, price_out = PRICES.get(model, (0.0, 0.0))
            spent = total_in / 1e6 * price_in + total_out / 1e6 * price_out
            if spent >= args.max_cost:
                print(f"Stopping: ${spent:.3f} spent, cap is ${args.max_cost:.2f}")
                report["stopped_at_cap"] = True
                break
            response = client.messages.parse(
                model=model,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": build_prompt(section.text)}],
                output_format=ExtractionResult,
                **build_request_kwargs(model, "low"),
            )
            total_in += response.usage.input_tokens
            total_out += response.usage.output_tokens
            triples = response.parsed_output.triples if response.parsed_output else []
            for t in triples:
                ok = span_appears_in(t.span, section.text)
                drug_stats["triples"] += 1
                drug_stats["verified"] += ok
                if not ok:
                    report["failures"].append(
                        {"drug": drug, "url": section.source_url, "span": t.span}
                    )
        total_triples += drug_stats["triples"]
        total_verified += drug_stats["verified"]
        report["drugs"][drug] = drug_stats
        print(f"{drug}: {drug_stats}", flush=True)

    price_in, price_out = PRICES.get(model, (0.0, 0.0))
    cost = total_in / 1e6 * price_in + total_out / 1e6 * price_out
    report.update(
        triples=total_triples,
        verified=total_verified,
        input_tokens=total_in,
        output_tokens=total_out,
        cost_usd=round(cost, 4),
    )
    print(
        f"\ntriples: {total_triples}  verified: {total_verified}  "
        f"failed: {total_triples - total_verified}  cost: ${cost:.3f}"
    )
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0 if total_triples == total_verified else 1


def cmd_timing(args: argparse.Namespace) -> int:
    """Check every curated timing-rule quote against its live label. Free."""
    import csv

    failed = 0
    with open(args.csv, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        query = parse_qs(urlparse(row["source_url"]).query)["search"][0]
        result = requests.get(
            f"{OPENFDA_BASE}/drug/label.json", params={"search": query}, timeout=30
        ).json()["results"][0]
        text = "\n\n".join(
            result.get("drug_interactions", []) + result.get("dosage_and_administration", [])
        )
        ok = span_appears_in(row["quote"], text)
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {row['entity_a']} + {row['entity_b']}")
    print(f"timing quotes: {len(rows) - failed}/{len(rows)} verified")
    return 0 if failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("recheck")
    extract = sub.add_parser("extract")
    extract.add_argument("drugs", nargs="+")
    extract.add_argument("--out")
    extract.add_argument("--max-cost", type=float, default=1.50, help="USD; stop before exceeding")
    timing = sub.add_parser("timing")
    timing.add_argument("--csv", default="data/timing_rules.csv")
    args = parser.parse_args(argv)
    return {"recheck": cmd_recheck, "extract": cmd_extract, "timing": cmd_timing}[args.mode](args)


if __name__ == "__main__":
    sys.exit(main())
