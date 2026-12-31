# Changelog

## 0.2.0 (2026-12-31)

- Flint now thinks before each build answer, up to 16,000 tokens. The default build answer limit went from 3,000 to 6,000 tokens.
- Both limits shrink to fit the context the server has loaded. LM Studio and llama.cpp report it. For other servers set `LLT_CONTEXT_TOKENS`, otherwise 8192 is assumed.
- Added side-by-side results in [docs/benchmarks.md](docs/benchmarks.md).

Builds with Flint take longer and use more tokens than in 0.1.0.

**Upgrading:** if you have your own `roster.json`, it keeps its old limits. Set `"max_tokens": 6000` and `"think_tokens": 16000` in its `build` stage to get the new behavior.

## 0.1.0 (2026-12-30)

First public release.
