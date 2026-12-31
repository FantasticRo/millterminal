# Flint on five hard questions

These results are for the **model on its own, without MillTerminal**. They show what the model can do, not what MillTerminal adds. For a side-by-side comparison, see [benchmarks.md](benchmarks.md). It is a later, separate set of runs, so its numbers differ from these.

**Model:** [Flint](https://huggingface.co/RecursiveSI/flint) by [Recursive](https://recursive.com/) ([team page on Hugging Face](https://huggingface.co/RecursiveSI)). The runs used the original Flint, not v1.1, as the 4-bit Q4_K_M file from [lmstudio-community](https://huggingface.co/lmstudio-community/flint-GGUF).

Each question asks for one complete Python module using only the standard library. A run passes only if every test for that question passes.

| Question | What it had to build | What makes it hard | Passed | Time per pass |
|---|---|---|---|---|
| `token_bucket` | A rate limiter that starts full, refills over time, and reports how long until enough tokens are available | Uses a supplied clock, must ignore a clock that runs backwards, and a refused request must remove nothing | 2 of 2 | 3-5 min |
| `expr_eval` | A calculator that reads text such as `2**-1` or `(1+2)*3` and returns the value | Powers group from the right, `-2**2` must be -4, bad input needs its own error, and `eval`, `exec` and `ast` are banned | 3 of 4 | 3-8 min |
| `bencode` | An encoder and a strict decoder for the data format used by BitTorrent files | Keys sort by raw bytes, malformed input such as `i03e` must be rejected, and lists nested 500 deep must decode | 3 of 4 | 7-13 min |
| `cron_next` | A function that finds the next time a five-field cron schedule will run | Handles ranges, steps and leap years, plus the rule that either day field can match when both are set | 3 of 4 | 6-13 min |
| `unified_diff` | A text comparison that returns changes in unified diff format | The diff must be the smallest possible, with exact line numbers and nearby changes merged into one block | 3 of 5 | 13-15 min |

**Total: 14 of 19 runs passed.**

## How to read this

- Run in November 2026 on one Tesla P40 (24 GB), with output limits of 32,000 tokens or more. Settings varied between runs.
- One `unified_diff` run is a retry, with a larger limit, of an attempt that ran out of room.
- With a 12,000 token limit, the same model passed 3 of 10. All 7 failures ran out of room.
- These are small samples. Expect different numbers on other hardware, settings or versions.
