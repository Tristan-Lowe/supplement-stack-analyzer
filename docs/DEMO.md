# 90-second demo

For a screen recording or a live walkthrough. Open
[stackanalyzer.vercel.app](https://stackanalyzer.vercel.app) in one tab and this
repo's README (Results section) in another. Every finding named below was checked
against the deployed snapshot on 2026-11-18.

| Time | On screen | Say |
|---|---|---|
| 0:00–0:12 | The checker, empty | "People stack supplements on top of prescriptions and nobody checks the combination. NLM shut down its free drug-interaction API in 2024, so I rebuilt that layer from FDA labels and NIH data." |
| 0:12–0:32 | Paste `Zoloft 50mg, St Johns Wort 300mg, Coumadin 5mg, ginkgo, Advil 200mg` | "Brand names resolve to the drug. Six findings, five of them major: St John's Wort against sertraline and warfarin, ibuprofen against both. Every finding shows the exact sentence from the FDA label and links to it." |
| 0:32–0:42 | Point at "Warfarin + Ibuprofen" | "That one comes through a drug class. The warfarin label warns about NSAIDs, and ibuprofen is an NSAID according to NLM's RxClass." |
| 0:42–0:55 | Paste `Vitamin D3 5000 IU, multivitamin, Vitamin D 2000 IU` | "It adds doses across products and converts IU to micrograms, but only where the conversion is exact, like vitamin D. 175 micrograms is over the 100 microgram upper limit. It also says it couldn't identify 'multivitamin'. It never pretends it checked something it didn't." |
| 0:55–1:08 | Paste `Synthroid 100mcg, calcium 600mg, iron 65mg` | "Timing: levothyroxine needs 4 hours away from calcium and iron. That rule is the label's own sentence, verified against the live label." |
| 1:08–1:30 | README, Results table | "The design rule: the model never decides whether an interaction exists. An LLM extracts quotes offline and each one has to appear verbatim in the source. Over the graph, the model disagreed with itself 228 times on severity, direction and evidence grade, so judgment goes to review and detection is a database lookup. Recall on an independent gold set is 13.6%, because only seven drug labels are ingested so far. I publish the miss rate because a safety tool should." |

## Backup lines if asked

- **Cost:** request time has no model and no database credential. The site ships a
  JSON snapshot of reviewed rows only. Extraction with Haiku 4.5 measured $0.039 per
  label section against $0.27 for Opus, with more interactions found.
- **Hardest bug:** fuzzy matching sent "Vitamin B1" to vitamin K, scoring 90 against
  "vitamin k1". The hand-written gold set missed it; a held-out run on real NIH label
  text caught it. Numbers and short tokens now have to match exactly.
- **What it is not:** not medical advice, not a clinical review. The graph was
  reviewed against the quotes on delegation, and that is recorded on every row.
