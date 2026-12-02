# Benchmark: model `claude-haiku-5-5`, 2 runs per task, max 30 steps, 900 s per run

Tokens are what the model itself reported for every call: input is the full prompt (cached text included), output is everything it generated (reasoning included). Per-call records are in `calls.jsonl`.

## Overall (averages per run)

| Library | Success | Model calls | Input tokens | Output tokens | Total tokens | First-call input | Wall s |
|---|---|---|---|---|---|---|---|
| browser-use-nojudge | 26/26 (100%) | 3.3 | 13,651 | 674 | 14,325 | 3,365 | 7 |
| selfbrowse | 25/26 (96%) | 5.0 | 16,642 | 510 | 17,151 | 2,306 | 8 |

## Totals across all runs

| Library | Runs | Model calls | Input tokens | Output tokens | Total tokens |
|---|---|---|---|---|---|
| browser-use-nojudge | 26 | 85 | 354,922 | 17,535 | 372,457 |
| selfbrowse | 26 | 129 | 432,689 | 13,247 | 445,936 |

## Only the 13 tasks every library passed (averages per run)

| Library | Model calls | Input tokens | Output tokens | Total tokens | Wall s |
|---|---|---|---|---|---|
| browser-use-nojudge | 3.3 | 13,651 | 674 | 14,325 | 7 |
| selfbrowse | 5.0 | 16,855 | 510 | 17,365 | 8 |

## Per task (successes / runs, average total tokens, model calls)

| Task | browser-use-nojudge | selfbrowse |
|---|---|---|
| T1-read-text | 2/2 · 7,312 tok · 2.0 calls | 2/2 · 7,847 tok · 3.0 calls |
| T2-search | 2/2 · 23,048 tok · 4.5 calls | 2/2 · 13,468 tok · 5.0 calls |
| T3-navigate | 2/2 · 16,176 tok · 4.0 calls | 2/2 · 15,965 tok · 6.0 calls |
| T4-cart | 2/2 · 25,422 tok · 5.5 calls | 2/2 · 19,564 tok · 7.0 calls |
| T5-login | 2/2 · 11,815 tok · 3.0 calls | 2/2 · 17,118 tok · 6.0 calls |
| T6-paginate | 2/2 · 24,635 tok · 5.5 calls | 2/2 · 21,568 tok · 7.0 calls |
| T7-live-hn (live) | 2/2 · 7,064 tok · 2.0 calls | 2/2 · 7,858 tok · 2.0 calls |
| T8-live-wiki (live) | 2/2 · 8,166 tok · 2.0 calls | 2/2 · 17,974 tok · 4.5 calls |
| U1-github (live) | 2/2 · 15,181 tok · 3.0 calls | 2/2 · 29,798 tok · 6.0 calls |
| U2-pypi (live) | 2/2 · 16,472 tok · 3.5 calls | 1/2 · 13,662 tok · 4.5 calls |
| U3-wikipedia (live) | 2/2 · 12,240 tok · 3.0 calls | 2/2 · 14,718 tok · 3.5 calls |
| U4-books (live) | 2/2 · 11,244 tok · 2.5 calls | 2/2 · 28,015 tok · 6.0 calls |
| U5-pydocs (live) | 2/2 · 7,452 tok · 2.0 calls | 2/2 · 15,416 tok · 4.0 calls |

## How the tokens were counted

| Library | Calls | Calls with no usage reported | Generic-tokenizer estimate of what was sent (not used above) |
|---|---|---|---|
| browser-use-nojudge | 85 | 0 | 252,152 |
| selfbrowse | 129 | 0 | 309,960 |

The estimate uses one generic tokenizer over each request body, JSON schemas included, so it is not the model's own count: a local model may read a response schema as a grammar rather than as prompt text, and a hosted model has its own tokenizer. Any call with no usage reported would make the totals too low; the column above should be 0.

## Failures

- rep1 U2-pypi selfbrowse: wrong answer: 'The latest version of httpx on PyPI is 0.29.0. Its project page states that HTTP'
