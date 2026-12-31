# MillTerminal

MillTerminal loops a local language model through planning, research, build, validate and review. The validate step is deterministic: it compiles the code, scans for stubs and runs the tests. No hosted model is used. Only an OpenAI-compatible server on your own machine, such as LM Studio.

Python is the supported language. C# and web (HTML, CSS, JavaScript) support is **experimental**.

## Why this is needed

Local models can write useful code, but they also leave stubs, break tests and say they are finished when they are not. If you use one through a chat window, you have to catch that yourself: run the code, paste the error back and ask again.

## What MillTerminal adds

MillTerminal runs that loop for you, and ordinary code, not the model, decides whether the work passes.

- **Checked results:** code must compile, contain no stubs and pass its tests before it is accepted.
- **Useful retries:** when a check fails, the next attempt gets the actual error, plus a review where one helps.
- **Clear limits:** you choose which files it may change, and it stops and reports failure instead of retrying forever.
- **Local and private:** prompts and code go to the model server on your own machine, with no hosted model and no per-token fees.
- **Easy to connect:** other tools can send a job and read the result as JSON.

Passing tests is only as good as the tests themselves, so review the changes before you rely on them.

## How it works

![MillTerminal data flow: plan, then research, build, validate and review for each chunk](docs/data-flow.svg)

Only the validate step can seal a chunk, and it never asks a model. A failed chunk goes back to build with the real test output, plus a review when the cause is not obvious. It is blocked when it runs out of attempts or stops making progress.

## Results with Flint

Five hard Python tasks, six runs each, on one Tesla P40. Every answer was graded by separate tests that the model never saw.

| | Flint alone | MillTerminal 0.1.0 | MillTerminal 0.2.0 |
|---|---|---|---|
| Passed | 20 of 30 | 8 of 30 | **26 of 30** |
| Wrong answers reported as done | 10 | 2 | 1 |
| Median time per run | 6.1 min | 2.1 min | 6.4 min |

Version 0.1.0 switched Flint's thinking off during builds and did worse than the model alone. Version 0.2.0 lets it think. It uses about twice the tokens of Flint alone, and it still passed only 2 of 6 on one task, `bencode`. The sample is small and 0.2.0 was tuned after seeing the 0.1.0 results on these same tasks. See [docs/benchmarks.md](docs/benchmarks.md) for every task and the limits of this test.

## Safety

The network guard is **not a security boundary**. Model-written code can still do harm. Run MillTerminal in a container or a virtual machine, and keep credentials and important files out of it. See [SECURITY.md](SECURITY.md).

## Install

You need Python 3.11 or newer and git.

Linux or macOS:

```
git clone https://github.com/FantasticRo/millterminal.git
cd millterminal
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[test]"
```

Windows (PowerShell):

```
git clone https://github.com/FantasticRo/millterminal.git
cd millterminal
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[test]"
```

The terminal UI needs one extra: `python -m pip install -e ".[tui]"`.

## Choose and load a model

Start a local server that speaks the OpenAI API (LM Studio listens on `http://localhost:1234/v1`) and load one instruction-tuned chat model that fits your card, with a context length of at least 8192 tokens. A model trained for code works best. See [docs/hardware.md](docs/hardware.md) for sizes by card.

One option is [Flint](https://huggingface.co/RecursiveSI/flint) by [Recursive](https://recursive.com/). See [how it did on five hard coding questions](docs/flint-hard-questions.md), tested on its own without MillTerminal, and the [side-by-side results](docs/benchmarks.md).

Tell MillTerminal which model to use with `LLT_MODEL` set to the id your server lists. If your server is elsewhere, set `LOCAL_LLM_ENDPOINT`.

```
export LLT_MODEL=your-model-id
```

On Windows PowerShell use `$env:LLT_MODEL = "your-model-id"`.

With Flint, each build thinks before it answers. How long it may think depends on the loaded context, up to 16,000 tokens, so a larger context can help on hard tasks. LM Studio and llama.cpp report the size themselves. For another server set `LLT_CONTEXT_TOKENS`, otherwise 8192 is assumed.

## Check your setup

```
millterminal doctor
```

`doctor` is read-only. It never loads a model or generates text. It reports whether the server answers, whether the model is listed, whether the context is large enough and whether the per-user folder is writable. Fix every line marked as a failure before you go on.

## Try the example

`examples/calc` holds a small module with one bug in `average()` and a test that fails because of it.

```
python -m pytest examples/calc/tests -q
```

The run fails. Now ask MillTerminal to fix it. Copy `examples/calc/request.json`, set `worktree` to the absolute path of your copy of `examples/calc`, then send the file to `run-json`:

```
millterminal run-json < request.json
```

On Windows PowerShell:

```
Get-Content request.json | millterminal run-json
```

Each output line is JSON; the last line is the result. Run the example tests again to check the fix yourself: a `succeeded` status is a report, not proof. The protocol is in [docs/protocol.md](docs/protocol.md).

To build a goal in an empty workspace instead:

```
millterminal --headless "write a function that reverses a string, with tests"
```

## Where files go

Settings and state live in a per-user folder (`%LOCALAPPDATA%\millterminal` on Windows, `~/.local/share/millterminal` on Linux). Set `MILLTERMINAL_HOME` to use another folder.

## Tests

```
python -m pytest tests -q
```

The tests need no model and no secret.

## Project files

[CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), [docs/hardware.md](docs/hardware.md), [docs/benchmarks.md](docs/benchmarks.md), [CHANGELOG.md](CHANGELOG.md), [LICENSE](LICENSE) (Apache 2.0).
