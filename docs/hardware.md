# Hardware presets

MillTerminal reads the `vram` block of `roster.json` to decide which models can be resident at once. Copy `llt/default_roster.json` to your per-user `roster.json` (see the README for where that is) and edit these values.

| Card | `total_mib` | `reserved_mib` | Model size to look for | Status |
|---|---|---|---|---|
| 8 GB | 8192 | 1200 | small model, about 4 to 7 GB of weights, context 8192 or more | untested |
| 12 GB | 12288 | 1200 | mid-size model, about 8 to 10 GB of weights | untested |
| 24 GB | 24576 | 1500 | larger model, about 16 to 20 GB of weights | untested |

The 12 GB row matches the shipped default roster. No row has been measured by the project, so all three are marked untested. Treat the numbers as starting points.

`reserved_mib` is memory left for the desktop and the model's context cache. If a model fails to load, raise it or pick a smaller model. To measure your own card, run `millterminal --measure-vram` with a model server running and read the output before using `--write`.

Whatever the card, the model must be served with a context of at least 8192 tokens. `millterminal doctor` checks this.
