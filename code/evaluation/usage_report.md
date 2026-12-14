# Token usage and cost report

Run that produced the submitted `output.csv` (500 scored requests). Generated 2026-12-13 18:26 by `code/evaluation/usage_report.py` from the per-call usage recorded in the plan cache and the media log.

## Rows by source

- `deterministic`: 300 rows
- `model`: 191 rows
- `model_repaired`: 9 rows

Model-written rows: 200. The other rows are the verified deterministic plan (no model call). Per-request averages below divide by all 500 requests in the run.

## Calls behind output.csv (per model and overall)

| Stage | Provider | Model | Calls | Input tokens | Output tokens | Total tokens | Avg tokens / request | Est. cost (USD) | Est. cost / request |
|---|---|---|---|---|---|---|---|---|---|
| media description (one-time) | Anthropic (Claude Code CLI `claude -p`, Pro subscription) | `claude-haiku-5-5` | 52 | 88,781 | 65,163 | 153,944 | 308 | 0.0502 | 0.00010 |
| media description (one-time) | Google (Gemini API, free tier) | `gemini-3.5-flash` | 23 | 52,775 | 56,053 | 108,828 | 218 | 0 billed (free tier) | 0 |
| planning (per case) | Anthropic (Claude Code CLI `claude -p`, Pro subscription) | `claude-haiku-5-5` | 212 | 3,165,489 | 1,356,729 | 4,522,218 | 9,044 | 1.2203 | 0.00244 |
| **Total** | | | **287** | **3,307,045** | **1,477,945** | **4,784,990** | **9,570** | **1.2705** | **0.00254** |

Output tokens include 965,829 extended-thinking tokens from the planning calls.

## How cost is estimated

- **Claude Haiku** runs through the Claude Code CLI on a Pro subscription, so nothing is billed per call. The cost shown is the API-equivalent `total_cost_usd` the CLI reports for each call (it already counts prompt-cache reads and writes at their own rates). Input tokens above include cache reads and writes.
- **Gemini** video descriptions used the free tier: $0 billed. No list-price estimate is added because the paid price for this model was not verified.
- Media descriptions are made once per file and cached; rerunning the pipeline reuses them, as it reuses the cached per-case plans, so a rerun with the shipped cache makes no model calls.

## Evaluator (not part of output.csv)

| Stage | Provider | Model | Calls | Input tokens | Output tokens | Total tokens | Avg tokens / request | Est. cost (USD) | Est. cost / request |
|---|---|---|---|---|---|---|---|---|---|
| evaluator judge | Anthropic (Claude Code CLI `claude -p`, Pro subscription) | `claude-sonnet-5-5` | 2 | 26,340 | 4,730 | 31,070 | 62 | 0.1527 | 0.00031 |
| **Total** | | | **2** | **26,340** | **4,730** | **31,070** | **62** | **0.1527** | **0.00031** |

