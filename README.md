# Supplement Stack Analyzer

[![ci](https://github.com/Tristan-Lowe/supplement-stack-analyzer/actions/workflows/ci.yml/badge.svg)](https://github.com/Tristan-Lowe/supplement-stack-analyzer/actions/workflows/ci.yml)

Finds interactions, redundancies, upper-limit breaches, and timing conflicts across
everything a person takes: supplements **and** prescriptions.

**Try it:** [stackanalyzer.vercel.app](https://stackanalyzer.vercel.app). Paste a stack, get cited findings.
**Demo script (90 s):** [`docs/DEMO.md`](docs/DEMO.md).

Most people who take supplements take several at once, often alongside medication,
with no check on whether those compounds fight each other. The failure modes are
concrete: St. John's Wort induces CYP3A4 and defeats SSRIs and statins; magnesium
chelates fluoroquinolone antibiotics; a multivitamin plus a B-complex plus a separate
B12 stacks the same ingredient three ways past a real toxicity ceiling. The only
reliable check today is a pharmacist, and most people never ask one.

---

## Why this is buildable now

**The NLM discontinued its free Drug Interaction API in January 2024**, with no
replacement. RxNorm name normalization survives; the interaction endpoints are gone,
and that data now sits behind DrugBank and Natural Medicines, both commercial.

The *primary sources*, however, are all still free and public:

| Source | Provides |
|---|---|
| [openFDA](https://open.fda.gov/) | Structured product labels, including free-text "Drug Interactions" sections |
| [NIH DSLD](https://dsld.od.nih.gov/) | 207,000+ dietary supplement labels with ingredient breakdowns |
| [NIH ODS](https://ods.od.nih.gov/) | Per-nutrient monographs and tolerable upper intake levels |
| [RxNorm / RxNav](https://rxnav.nlm.nih.gov/) | Drug name normalization, RxCUI identifiers |

So the structured, free supplement–drug interaction layer no longer exists, which is
why every free checker out there is thin. Rebuilding that layer by extracting it from
primary sources is the actual product.

---

## The rule the whole design rests on

> **The LLM never decides whether an interaction exists.**

It does exactly two jobs: parse messy input into normalized compounds, and turn an
already-retrieved fact into readable prose. Interaction **detection** is a
deterministic database lookup.

That single constraint buys three things at once:

- **Auditability.** Every stored claim carries a verbatim source span, verified
  programmatically before storage. No span, no triple, enforced at the gate, not by
  convention.
- **Cost.** The expensive model work happens offline in batch. A user request costs
  a database query.
- **Substance.** This is a retrieval and data-engineering system, not a chatbot with
  a system prompt.

---

## Architecture

```mermaid
graph TD
    subgraph BUILD["Build time: offline, one-time cost per label"]
        A["Sources<br/>openFDA labels · NIH DSLD · NIH ODS · RxNorm · RxClass"] --> B["Entity registry<br/>755 entities · 2,571 aliases · 30 drug classes"]
        A --> C["LLM extraction, Haiku 4.5<br/>schema-enforced triples"]
        C --> D{"Span verification<br/>quote must appear in the label"}
        D -- fails --> G["Quarantine<br/>never silently dropped"]
        D -- passes --> E["Validation gates<br/>resolve · dedup · conflict records"]
        B --> E
        E -- unresolved --> G
        E --> R["Review<br/>audit trail on every row"]
        R --> F[("Postgres, Neon")]
    end
    subgraph SHIP["Deploy"]
        F --> S["build_site.py<br/>exports PUBLISHED rows only"]
        S --> J2["JSON snapshot<br/>shipped inside the function"]
    end
    subgraph RUN["Request time: no LLM, no database credential"]
        H["Pasted stack"] --> I["Parse + resolve<br/>exact, salt-strip, guarded fuzzy"]
        I --> J["4 deterministic checks<br/>pairwise incl. class · redundancy · upper limits · timing"]
        J2 --> J
        J --> K["Ranked findings<br/>each with a verbatim cited quote"]
    end
```

The analysis engine runs four independent checks: **pairwise** interaction lookup,
**redundancy** across products, **cumulative dose** against upper intake limits, and
**timing** separation rules.

---

## Design decisions, and why

**Interaction detection is a lookup, never a generation.** Pure runtime RAG was
considered and rejected. Its failure mode is a *silent miss*: retrieval comes back
empty and the tool reports a confident all-clear. That is the worst possible outcome
for a safety tool, and it is invisible in testing.

**The system never says "you are safe."** It says *"no known interactions among the N
compounds we could identify."* Those are different claims, and the difference is the
entire ethical and legal posture of the product.

**Units are converted only where the factor is exact.** Vitamin D has one (40 IU =
1 mcg), so "Vitamin D 5000 IU" is reported as 125 mcg against the 100 mcg limit, with
both numbers shown. Vitamin A and E IU convert differently by chemical form, so a
mismatched unit skips the check and says so. A wrong conversion would produce a false
all-clear on a toxicity ceiling, which is worse than no answer.

**The checks never go silent.** An entity whose doses can't all be measured is still
assessed on the part that can be. If the measurable portion alone exceeds the ceiling,
that's a certain breach regardless of the rest. Otherwise the user is told the check
was incomplete, because silence reads as an all-clear.

**Confidence measures corroboration, not repetition.** Corroboration requires new
span *content*, not merely a new URL. Deduplicating by URL alone is not enough:
generic drugs carry the same FDA-mandated wording under every manufacturer's label
id, so one sentence reaches the pipeline under five distinct URLs. Counting those
as five independent sources would be self-corroboration in disguise, in the very
number used to rank findings by trustworthiness.

**Ambiguity is surfaced, never guessed.** `"Vitamin B"` doesn't resolve to anything and
doesn't pretend to. Two entities sharing an alias return `Ambiguous` with both
candidates rather than silently picking one. `ALA` is deliberately absent from the
abbreviation table. It means alpha-*lipoic* acid or alpha-*linolenic* acid depending
on context, and picking one would be a guess.

**Human review decisions are not overridden.** An interaction a reviewer marked
`REJECTED` stays rejected even when a later, higher-severity source arrives. Evidence
still accrues so the call can be revisited deliberately.

---

## Results: measured, not claimed

Every number below comes from a script in this repo, run against real data. The date
says when it was last measured.

| | Result | How it was measured |
|---|---|---|
| Every published quote re-verified against today's live FDA label | **258 / 258** (12 more cite labels openFDA has since withdrawn) | `python -m evals.run_span_eval recheck`, 2026-11-18 |
| Quarantined span failures after the verifier fix | 2 of 3 recovered; the third is a real model edit and stays rejected | same run |
| Timing-rule quotes vs live label | **7 / 7** | `python -m evals.run_span_eval timing`, 2026-11-18 |
| Entity resolution, hand-written gold set | **144 / 144**, 0 wrong | `evals/run_resolution_eval.py`, CI gate |
| Entity resolution, held out: 105 names from real NIH DSLD labels | 50 resolved, **0 wrong** | [`evals/HELDOUT.md`](evals/HELDOUT.md) v2 |
| Interaction recall, independent gold set (NCCIH and FDA consumer pages) | **6 / 44 (13.6%)** | `evals/run_interaction_eval.py`, CI gate |
| Tests | 232, no network or API calls | `pytest` |

**Read the recall row as a coverage number.** The gold set comes from sources the
pipeline never reads. 37 of the 38 misses are pairs whose drug label has not been
ingested yet (cyclosporine, digoxin, simvastatin, and so on), and 1 is a name the
registry does not hold. Recall grows by ingesting more labels. It is reported here
because a safety tool should publish its miss rate, and the CI gate blocks any change
that lowers it.

### The knowledge graph

Seven FDA drug labels ingested (levothyroxine, warfarin, sertraline, atorvastatin,
omeprazole, ciprofloxacin, alendronate), plus a curated supplement registry and 30
drug classes with membership from NLM RxClass.

| Graph, 2026-11-18 | |
|---|---|
| Entities | 755 (644 drugs, 44 nutrients, 34 herbs, 30 drug classes, 3 other) |
| Aliases | 2,571, incl. RxNorm brand and salt names |
| Published interactions | 154: 6 contraindicated, 52 major, 76 moderate, 19 minor, 1 theoretical |
| Rejected at review | 2 |
| Reached through a drug class | 32 (e.g. warfarin + ibuprofen, via "NSAIDs") |
| With a supplement or food on one side | 20 (warfarin + vitamin K / ginkgo / garlic, sertraline + St John's Wort, ...) |
| Evidence rows, each a verified verbatim quote | 270 |
| Timing rules | 7 (levothyroxine, ciprofloxacin and alendronate against calcium, iron, zinc, magnesium) |
| Upper intake limits | 15 nutrients, from NIH ODS |
| Quarantined, never guessed | 167 unresolved names, 3 span failures |

### Why the model never judges

| Disagreements recorded between extractions of the same pair | |
|---|---|
| Total | **228**, on 87 of 156 interactions |
| Evidence grade | 101 |
| Severity | 71 |
| Direction | 56 |

The model quotes its source almost perfectly and disagrees with itself constantly
about severity and evidence strength. **That is the empirical case for the whole
design**: trust the model for transcription, never for judgment. Detection is a
database lookup, and every consequential claim went through review.

### What the span failures were

At ingestion time, 563 of 566 extracted quotes verified. All 3 failures were traced:

- **Two were not model errors.** The ciprofloxacin label ends a sentence with a
  period inside its own italic markup, and openFDA's text export renders that as
  "reported ." The model quoted it as "reported." The verifier now ignores whitespace
  before closing punctuation and after opening punctuation. Nothing else is forgiven,
  and a test checks that words still cannot be joined.
- **One was.** The model deleted "(See above)" from a levothyroxine quote. The check
  still rejects it, as it should. The extraction prompt now tells the model to keep
  cross-references or end the quote before them.

### Extraction model, chosen by measurement (2026-08-31)

One real FDA section, same prompt, all spans verified:

| Model | Triples | Cost |
|---|---|---|
| Opus 5 | 49 | $0.27 |
| Sonnet 5 (effort low) | 31 | $0.061 |
| **Haiku 4.5** (chosen) | **51** | **$0.039** |

Haiku found more interactions than Opus at a seventh of the cost, the opposite of the
prediction. Extraction is a one-time cost per document; request time is a lookup with
no model in it.

### Entity resolution, measured on text we did not write

The gold set was expanded from 21 to 139 cases *before* the resolver was changed, and
scored 38.8% with 11 wrong answers at that point. The held-out run matters more than the
100%, because it caught what the gold set missed: `Vitamin B1` resolving to vitamin K
(fuzzy score 90 against "vitamin k1"). Numbers and one- or two-letter tokens are now
identity, never spelling. A drug can never win a fuzzy match (escitalopram scored 91
against citalopram), and a brand is accepted only if its ingredients are exactly one
drug (RxNorm lists Caduet, which is atorvastatin plus amlodipine, as an atorvastatin
brand).

### Who reviewed it

Every interaction was reviewed against its verbatim FDA quote by Claude, acting on the
author's delegation. That is recorded on each row (`reviewed_by`, `reviewed_at`,
`review_note`, and the original value of any corrected field), and the decision files
are in [`data/reviews/`](data/reviews/). It is a careful review, **not a clinical one**.
A pharmacist review of the major and contraindicated rows comes before any clinical use.

### Scope: what v1 does not do

- **Coverage is seven drug labels.** A drug that has not been ingested has no
  interactions in the graph. The checker then says it found none *among the compounds
  it could identify*, never that a stack is safe.
- **No branded-product expansion.** "Centrum Silver" is reported as not identified
  rather than expanded into its ingredients.
- **Regex input parser, no LLM parser.** Dose and unit parsing is deterministic.
- **No generated explanations.** Findings show the verified label quote and nothing
  written by a model at request time.

## Setup

```bash
python -m venv .venv && .venv/Scripts/activate
pip install -e ".[dev]"
cp .env.example .env    # then fill in DATABASE_URL and ANTHROPIC_API_KEY
alembic upgrade head
```

`DATABASE_URL` must name the driver explicitly: `postgresql+psycopg://...`, not
`postgresql://...`.

## Usage

```bash
ssa init-db                                      # create schema (or: alembic upgrade head)
ssa seed                                         # upper limits, synonyms, curated supplements
ssa ingest levothyroxine                         # extract interactions from openFDA labels
ssa enrich                                       # add RxNorm brand and salt names
ssa replay                                       # retry quarantined triples, offline
ssa review list                                  # interactions awaiting a decision
ssa analyze "Zoloft 50mg, St Johns Wort 300mg"   # analyze a stack
```

`ssa ingest` calls the Anthropic API and costs money. Nothing else does.

Example output:

```
2 findings across 1 identified compound, from 2 entries entered.

[MAJOR] Vitamin B6 exceeds its tolerable upper intake level
  Your total Vitamin B6 intake is 120 mg per day from Vitamin B6 x2, above the
  published adult upper limit of 100 mg. Chronic intake above this level is
  associated with peripheral neuropathy.
  source: https://ods.od.nih.gov/factsheets/VitaminB6-HealthProfessional/

[MINOR] Vitamin B6 appears more than once
  Vitamin B6 appears in 2 products (Vitamin B6 x2), totalling 120 mg per day.

This tool reports published information for education. It is not medical advice
and does not replace a pharmacist or physician.
```

## The public checker

`site/` is the deployed checker: a static page and one Python function on Vercel. The
deployment never touches the production database. `scripts/build_site.py` exports only
**published** interactions to a JSON snapshot that ships inside the function and loads into
in-memory SQLite, so no credential is deployed and nothing pending review can leak.

```bash
python scripts/build_site.py      # snapshot + page (numbers filled from the data)
python scripts/serve_site.py      # local, same headers as production
cd site && vercel deploy --prod
```

Security: strict CSP (no inline script or style), HSTS, framing denied, DOM built with
`textContent` only, citation links allowlisted on both sides, same-origin + JSON-only +
size caps + rate limit on the API, no request logging.

## Tests

```bash
pytest -v && ruff check src tests evals
```

232 tests. No test makes a network call or an API call. HTTP is mocked with
`responses`, the Anthropic client with `MagicMock`. Tests run against in-memory
SQLite; production is Postgres, and all column types are kept portable.

---

## Stack

Python 3.11+ · SQLAlchemy 2 · Alembic · Postgres (Neon) · Pydantic v2 ·
Anthropic SDK (`claude-haiku-4-5` for extraction) · pytest · ruff

---

## Not medical advice

This is an educational information tool. It reports published findings with citations
and does not make patient-specific treatment recommendations. It does not replace a
pharmacist or physician.
