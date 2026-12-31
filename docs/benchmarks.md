# Flint alone and with MillTerminal

Run on 30 and 31 December 2026. The five tasks are described in [flint-hard-questions.md](flint-hard-questions.md).

## Passed, out of 6 runs per task

| Task | Flint alone | MillTerminal 0.1.0 | MillTerminal 0.2.0 |
|---|---|---|---|
| `token_bucket` | 6 | 4 | 6 |
| `expr_eval` | 4 | 2 | 6 |
| `cron_next` | 2 | 0 | 6 |
| `unified_diff` | 4 | 0 | 6 |
| `bencode` | 4 | 2 | 2 |
| **Total** | **20 of 30** | **8 of 30** | **26 of 30** |

## Cost and honesty

| | Flint alone | MillTerminal 0.1.0 | MillTerminal 0.2.0 |
|---|---|---|---|
| Median time per run | 6.1 min | 2.1 min | 6.4 min |
| Median tokens per run | 15,439 | 19,904 | 33,761 |
| Correct answers per hour | 5.3 | 8.8 | 6.2 |
| Wrong answers reported as done | 10 | 2 | 1 |

Flint alone has no test step, so every answer it gives counts as "done".

## Median minutes per run

| Task | Flint alone | MillTerminal 0.1.0 | MillTerminal 0.2.0 |
|---|---|---|---|
| `token_bucket` | 3.1 | 0.3 | 2.8 |
| `expr_eval` | 5.5 | 1.6 | 4.0 |
| `cron_next` | 4.3 | 2.4 | 4.6 |
| `unified_diff` | 14.4 | 3.0 | 11.1 |
| `bencode` | 8.1 | 2.1 | 17.3 |

## What changed between the versions

Version 0.1.0 switched Flint's thinking off during builds and capped each answer at 3,000 tokens. Version 0.2.0 allows up to 16,000 tokens of thinking and 6,000 for the answer. Both changed together, so these runs cannot say how much each one helped.

## Setup

- **Model:** the original [Flint](https://huggingface.co/RecursiveSI/flint) (not v1.1), as the Q4_K_M file from [lmstudio-community](https://huggingface.co/lmstudio-community/flint-GGUF).
- **Hardware:** one Tesla P40 (24 GB), with part of the model on the CPU and a context of 100,000 tokens.
- **Servers:** LM Studio and standalone llama.cpp, both on llama.cpp build b13632. Each task ran with three seeds on each server.
- **Limit:** 30 minutes per run.
- **Grading:** separate hidden tests, run outside the engine. MillTerminal also had a small visible test file made from the examples in the task text. Flint alone saw those examples only as text.

## How far to trust this

- **The sample is small.** The two servers mostly gave the same answer for the same seed, so 30 runs are closer to 15 independent tries.
- **0.2.0 was tuned on these tasks.** The change was made after seeing the 0.1.0 results here. New tasks would be a fairer test.
- **`bencode` did not improve.** Three of its four failures used every attempt and still failed a visible test. The fourth passed the visible tests and failed the hidden ones.
- **`cron_next` and `unified_diff` ran on a development build** made before thinking was fitted to the loaded context. At this context size the limits are the same.
- **Smaller contexts are not measured.** With less context there is less room to think, so expect weaker results on hard tasks.
- Expect different numbers with other models, hardware or settings.
