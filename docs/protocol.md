# Process protocol, version 1

`millterminal run-json` reads one JSON object on the first line of stdin and writes JSON lines to stdout. Nothing else goes to stdout. Diagnostics go to stderr.

Request fields: `protocol` (1), `goal`, `worktree` (absolute folder), `allowed_files` (relative paths or globs), and optional `read_only_tests`, `verify` (an argv list, run without a shell) and `model`.

On a retry the caller may add `previous`: `{"summary": "<why it failed>", "draft": {...}}`, both optional. `draft` is the object a failed result returned. Its files are used only if they are in `allowed_files`, are not read-only tests and do not exist yet.

Event line: `{"type": "event", "kind": "<engine event kind>", "text": "<short text>"}`

Last line, exactly one: `{"type": "result", "protocol": 1, "status": "...", "summary": "...", "changed_files": [...]}`

A failed result may also carry `draft`: `{"files": {"<path>": "<text>"}, "passed": 15, "total": 21, "failing": ["<test id>"]}`, the best version that ran. It is not left in the worktree. `draft` may include `review`, the reviewer's advice on exactly that version; send it back unchanged and the retry prompt will include it.

| Status | Meaning | Exit |
|---|---|---|
| succeeded | every chunk passed the gate and `verify`, if given, exited 0 | 0 |
| failed | the build or `verify` failed, or the request was invalid | 1 |
| infeasible | the planner refused the goal | 3 |
| unavailable | the model server or model could not be used | 4 |
| cancelled | the caller cancelled | 5 |

To cancel, the caller writes `{"type": "cancel"}` on a new stdin line. Closing stdin is not a cancel. The caller must still be ready to kill the process tree. A caller must run its own checks: `succeeded` is a report, not proof.
