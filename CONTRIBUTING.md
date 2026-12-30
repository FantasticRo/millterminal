# Contributing

1. Fork and clone the repo, then run `python -m pip install -e ".[test]"`.
2. Run `python -m pytest tests -q`. No model or secret is needed: tests use temporary folders and fake local servers.
3. Keep the import name `llt`. Do not weaken a gate check to make a test pass.
4. Do not commit personal paths, names, emails, keys or databases. `tests/test_repo_hygiene.py` scans tracked files for them.
5. Open a pull request with a short description of the change and the tests that cover it.

Before a first push, run `python tools/check_publish.py [REF]` from the repository root. It applies the same hygiene rules to every commit message and every version of every file reachable from `REF` (default `HEAD`), prints one line per problem and exits 1 if any are found. If history has problems, publish a new parentless commit of the clean tree instead.
