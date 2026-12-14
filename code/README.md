# Campaign budget agent — "Are the Campaigns Working?"

For each client request, the agent decides which ads to fund, where, and how much. It can also recommend a
creative edit or a test. Every row is checked by a deterministic verifier and reviewed by an evaluator.

## Setup

- Python 3.11 or newer (developed on 3.14). The code uses the **standard library only**, so
  `requirements.txt` lists nothing to install.
- Put this folder at `code/` in the challenge checkout so that `../dataset/` holds the kickoff inputs
  (the SQLite files, CSVs and `media/`). `output.csv` is written to the checkout root.
- To make new model calls (not needed to reproduce the submitted CSV):
  - Agent and image model: the Claude Code CLI (`claude`) signed in, or set `CLAUDE_BIN` to its path.
    The earlier OpenCode provider (`--provider opencode`) needs the `opencode` CLI.
  - Video descriptions: `GOOGLE_API_KEY` in the environment or in `.env` at the checkout root
    (see `.env.example`).

## Reproduce `output.csv` (one command)

```bash
python code/main.py --offline
```

This replays the run behind the submission: it loads the shipped cache in `code/cache/` (model plans per
case and media descriptions), writes the deterministic plan for every case the model did not handle,
rebuilds `output.csv` and the traces, and makes **no model calls**. It takes a few seconds and the output
is byte-identical to the submitted file.

Fresh model run (new calls, results can differ; see *Nondeterminism*):

```bash
python code/campaigns/media.py --images-with claude            # one-time image + video descriptions
python code/main.py --provider claude --model haiku --group 1 --workers 4 --force
```

Other entry points:

| Command | What it does |
|---|---|
| `python code/main.py --samples --provider claude --model haiku` | Run the 37 worked samples into `sample_run.csv` |
| `python code/score_samples.py --plans <csv>` | Compare a sample run with the worked answers |
| `python code/main.py --no-llm` | Deterministic plans only (dry run) |
| `python code/evaluation/main.py [--judge N]` | Evaluator → `evaluation/evaluation.md` |
| `python code/evaluation/usage_report.py` | Token and cost report → `evaluation/usage_report.md` |

## How the agent works

```
dataset ─► campaigns/data.py (load + index) ─► campaigns/tools.py (tools, every call logged)
        ─► evidence bundle ─► model (Claude Haiku, runtime/campaign-planner.md) ─► JSON plan
        ─► campaigns/assemble.py (metrics + refs from code) ─► campaigns/verify.py
        ─► errors? one repair round with the error list ─► still errors? verified allocation from the rule
        ─► output.csv row + traces/<case_id>.json
```

1. **Tools** (`campaigns/tools.py`): `get_request`, `get_brief`, `list_scopes`, `query_performance`
   (every ad × scope pair with metrics at the cutoff), `get_ad_limits` (every limit version published by
   `as_of`, and which one is in force), `get_ads`, `inspect_creative` (cached image/video descriptions with
   on-image text, its vertical position, and timestamps in ms), `get_ab_tests`, `get_video_segments`,
   `get_peer_benchmarks`, `get_candidate_plan`. Each call and its result size go into the case trace.
2. **Cutoff.** Only records with `reported_on ≤ as_of` (deliveries by date) are used. A report that settles
   after the cutoff makes the metric `pending`; no data or a zero denominator makes it `unavailable`.
3. **Metrics are computed by code** (`campaigns/metrics.py`): spend, confirmed outcomes, cost per outcome,
   net value (outcomes × value − spend − incentive), secondary rate with numerator and denominator, and
   `meets_limit` with the client's operator. The model never writes numbers into `decision_metrics_json`.
4. **Default rule** (`campaigns/candidates.py`): fund client ads in eligible scopes whose primary metric
   is confirmed and whose secondary metric meets the limit, best first, within the scope cap, the ad limit in
   force, and the budget. The rest stays unallocated.
5. **Model step.** The model reads the bundle and does the parts that need reading: whether a
   `measurement_definition` matches the success event, which limit version a reason text says applies,
   conditions written in the question, creative details, A/B findings and test design. It may change the
   default allocation only with a cited record as the reason.
6. **Verifier** (`campaigns/verify.py`): eligibility, client ad, fundability, caps, budget,
   `unallocated = budget − allocations`, metric values against recomputation, A/B ids, evidence ids exist and
   predate `as_of`, JSON shape, and no mention of internal tooling.

### How comparison results are used

`get_ab_tests` returns only comparisons whose arms ran in the case's own scopes and were reported by the
cutoff, with both arms' deliveries and metrics computed like any other pair. The prompt requires the
model to report each one as `analyzed`, to say how primary and secondary moved and which arm met the
limit, and to credit a single element only when `held_fixed` shows the others were held constant
(otherwise it compares the full ads). For language tests it checks both copy language and audience
language. When the question asks for a new test, the plan gives arms, `varied`, `held_fixed`, a
`decision_rule` on primary and secondary results, and, if prices or dates are given, `estimated_cost_usd`,
`available_for_test_usd` (budget left after rollout), `fits_budget` and `fits_deadline` with the arithmetic.

### Which cases get a model call

`campaigns/router.py` sorts the 500 requests into four groups: (1) extra ask + data trap, (2) data trap
only, (3) extra ask only, (4) plain allocation on clean data. The model runs on the groups passed with
`--group`; every other case gets the verified deterministic plan. `evaluation/usage_report.md` lists how
many submitted rows came from the model.

## How the evaluator reviews decisions

`evaluation/main.py` gives one verdict per scored case in `evaluation/evaluation.md`:

- **Evidence**: the trace shows the brief, scopes, performance and limits were retrieved, creative was
  inspected when the question is about creative, every cited id exists and predates `as_of`, and each funded
  pair cites its own scope and delivery/outcome records.
- **Reasoning**: decision metrics match a recomputation; analysed A/B tests exist and predate the cutoff;
  proposed tests have a decision rule and consistent cost fields when a price is named; a question about a
  test or creative that gets no comparison or creative answer is flagged.
- **Decision**: all verifier rules on allocations, plus a WARN when the plan funds different pairs than the
  default rule, so a reader checks the cited reason.
- **Claude judge** (`--judge N`): `claude -p --model sonnet` (a different model from the Haiku agent) reads
  the request, the plan and the recomputed metrics for N cases and grades the three dimensions.

Calibration: the 37 worked answers pass the verifier with no hard error, and the agent's sample run matches
36 of 37 worked allocations exactly.

## Cost and nondeterminism

- Token counts and costs per model are in `evaluation/usage_report.md`. Claude calls run through the Claude
  Code CLI on a subscription; the report shows the API-equivalent cost the CLI returns. Gemini ran on the
  free tier.
- Model replies vary between runs even with the same bundle, so a fresh `--force` run can word rationales
  differently and, rarely, choose a different allocation. Numbers, eligibility and budget rules do not vary:
  they come from code, and the verifier rejects plans that break them. `--offline` replays the cached replies.
- Every model reply is cached per case (`cache/plans/scored/`), and media descriptions per file
  (`cache/media/`). A quota refusal stops the run without caching a fallback, so the next run resumes.

## Layout

| Path | Contents |
|---|---|
| `main.py` | Pipeline entry point |
| `campaigns/` | Data loading, tools, metrics, default rule, router, model runner, assembly, verifier, media pass |
| `runtime/campaign-planner.md` | Agent system prompt; `runtime/opencode.json` the OpenCode agent config |
| `evaluation/` | Evaluator, usage report script, `evaluation.md`, `evaluation.json`, `usage_report.md` |
| `traces/` | One agent trace per scored case: tool calls, model attempts, verifier results, usage |
| `cache/` | Model plans, media descriptions and the media usage log behind the submitted run |
| `score_samples.py`, `smoke_test.py` | Sample scoring and the model smoke test used during development |
| `.env.example` | Configuration template (no keys) |
