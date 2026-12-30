"""Prompt templates shared by the LocalMill stages."""

PLAN_PROMPT = """You are decomposing a PYTHON software goal into small, independently testable chunks.

GOAL
{goal}

WHAT THE BUILDER IS ALLOWED TO DO (a chunk that needs anything else CANNOT be built)
{rules}

{feasibility}

{{"infeasible": "one sentence naming exactly what it would require"}}

OTHERWISE -- which is the normal case -- reply with ONLY a JSON array, no prose,
no code fences:
[
  {{"name": "short name", "module": "thing.py",
    "spec": "what this chunk implements, 2-3 sentences",
    "acceptance": "what its tests must prove"}}
]

RULES FOR THE CHUNKS
- Between 3 and 8 chunks. Fewer is better than more.
- Each chunk must be buildable in one file plus one test file, and must be
  meaningful on its own. No chunk may be "write the tests" or "refactor".
- Order them so that a chunk only depends on chunks before it.
- `module` is a Python file path like "fees.py". Use only lowercase snake_case
  names, and give each chunk a DIFFERENT module -- one file per chunk.
- `acceptance` states what a test must prove, concretely, in one sentence, and
  must be provable by a test that runs offline with no third-party package.
- NEVER write a literal contract address, hash or other chain constant in `spec`
  or `acceptance`. You do not know them and the builder already has the verified
  list. Write "the verified PancakeSwap router address", never "0x...". An
  acceptance criterion naming a wrong address makes the chunk IMPOSSIBLE: the gate
  refuses any address that is not on the verified list, so the test can never pass."""

RESEARCH_PROMPT = """You are preparing to implement ONE chunk of a PYTHON project. Do not write code.

PROJECT GOAL
{goal}

THIS CHUNK
name: {name}
spec: {spec}
must prove: {acceptance}

ALREADY BUILT (do not re-implement, but you may call into it)
{existing}
{facts}
Write at most 200 words of implementation notes covering only:
1. The exact Python function/class signatures this chunk should expose, with
   Python type hints (int, str, Decimal, bytes -- NOT bigint/number/string).
2. Edge cases the tests must cover.
3. Anything in the already-built code this must reuse rather than duplicate.

This is Python 3, standard library only. Do not mention JavaScript or TypeScript
types, BigInt literals such as 10n, or any npm package.
No code blocks. No preamble. Notes only."""

BUILD_PROMPT = """Write a complete Python module and its pytest test file.

HARD RULES (each of these is checked by a deterministic gate -- there is no
credit for a plausible-looking violation)
{rules}

ALREADY BUILT (import from these rather than redefining them)
{existing}
{facts}
PROJECT GOAL
{goal}

CHUNK TO IMPLEMENT
name: {name}
spec: {spec}
must prove: {acceptance}
module path: {module}
test path: {test_path}

IMPLEMENTATION NOTES
{research}
{feedback}
Output EXACTLY this format and nothing else:

=== FILE: {module} ===
<complete module source>
=== FILE: {test_path} ===
<complete test source>
=== END ==="""

# The system prompt for the build stage, which OVERRIDES the `codegen` role's own.
#
# It has to, because the role and the stage want different things and the role was
# written first. `codegen`'s system prompt says: "You write ONE complete,
# self-contained Python module... Output ONLY the module source: no markdown, no
# code fences, no commentary before or after." BUILD_PROMPT asks for TWO files
# wrapped in delimiters -- which, read literally, are the commentary the role
# forbids. Every build ran with that contradiction in the context; short trivial
# chunks are where it tipped, and the delimiters lost.
BUILD_SYSTEM = """You write complete, runnable Python. A deterministic harness reads
your answer -- not a human and not a model -- so the SHAPE of the answer is part of
the task, not decoration on it. Emit each file between the `=== FILE: <path> ===`
delimiters the prompt gives you, nothing before the first delimiter and nothing
after `=== END ===`. Never wrap a file in a markdown code fence, and never write the
path as a `# comment` in place of a delimiter: an answer the harness cannot split
into files is discarded unread, however good the code inside it was.

Implement every symbol the spec names, with the names and signatures given.
Correctness over cleverness. If part of the spec genuinely cannot be done with what
is available, `raise NotImplementedError` with a message saying what is missing --
never a stub, never a silent None or success flag, and never a plausible-looking
constant you are not certain of."""

# A rejected FORMAT is not a failed VALIDATION and must not be fed back as one.
# RETRY_FEEDBACK quotes the previous answer under "THE PREVIOUS ATTEMPT FAILED
# VALIDATION", which on 2026-08-09 handed the builder its own fenced answer as the
# thing to fix; it re-emitted it twice (237 -> 241 -> 252 tokens, same shape) and the
# chunk blocked. So this variant says what was actually wrong, does not quote the
# shape we are trying to stop, and tells it not to touch the logic.
FORMAT_FEEDBACK = """
YOUR PREVIOUS ANSWER WAS DISCARDED WITHOUT BEING READ. The code may well have been
correct -- the problem is that it was not wrapped in the delimiters below, so the
harness could not tell where one file ended and the next began.

Do NOT rewrite the logic and do NOT diagnose a bug; there is no evidence of one.
Emit the same two files again with these EXACT lines present, verbatim:

=== FILE: {module} ===
=== FILE: {test_path} ===
=== END ===

The path belongs ON the delimiter line. Do not put it in a `# comment` instead, and
do not wrap either file in ```python.
"""

# --- in-repo variants ---------------------------------------------------------
#
# The two prompts above assume LLT's NATIVE mode: a fresh flat workspace where a
# chunk invents a module and its test together, and the test lands at the
# hardcoded `tests/test_<stem>.py`. In-repo (the kanban `builder: local`
# adapter) every one of those assumptions is wrong:
#
#   * the files ALREADY EXIST and are addressed by the repo-relative paths in the
#     card's `touch:` globs, so a path this stage invents matches no glob and the
#     sandbox refuses the write;
#   * a `tests/` directory may not exist, and the card's tests live wherever the
#     repo puts them -- `kanban/test_observations_db.py`, not `tests/test_*.py`;
#   * the PLAN already gives the test file its own chunks, so demanding a second
#     file per chunk asks for work that is somebody else's chunk.
#
# `project-c/t17` proved all three on 2026-09-08. After the plan-stage
# path fix its chunks were finally correct (`kanban/kanban_db.py` x4,
# `kanban/test_observations_db.py` x4) and the build stage STILL refused every
# write, because it demanded `tests/test_kanban_db.py` alongside each one.
#
# So in-repo a chunk writes exactly ONE file: its own module. The per-chunk TDD
# pairing is deliberately given up here -- it is not meaningful when the test
# file is a separate planned chunk -- and the card's own `verify:` command plus
# Claude's Local Review remain the real gate on the result.
BUILD_PROMPT_INREPO = """Write the complete contents of ONE Python file that already
exists in a larger project.

HARD RULES (each of these is checked by a deterministic gate -- there is no
credit for a plausible-looking violation)
{rules}

THE PROJECT AS IT STANDS (this file may already be among these -- you are editing,
not creating from nothing, so PRESERVE everything already in it that the spec does
not tell you to change)
{existing}
{facts}
PROJECT GOAL
{goal}

CHUNK TO IMPLEMENT
name: {name}
spec: {spec}
must prove: {acceptance}
file to write: {module}

IMPLEMENTATION NOTES
{research}
{feedback}
WRITE EXACTLY ONE FILE. Do not invent a companion test file: if this chunk's work
is a test, `{module}` IS that test file. Any other path is refused by the sandbox.

Output EXACTLY this format and nothing else:

=== FILE: {module} ===
<complete file source>
=== END ==="""

FORMAT_FEEDBACK_INREPO = """
YOUR PREVIOUS ANSWER WAS DISCARDED WITHOUT BEING READ. The code may well have been
correct -- the problem is that it was not wrapped in the delimiters below, so the
harness could not tell where the file began and ended.

Do NOT rewrite the logic and do NOT diagnose a bug; there is no evidence of one.
Emit the same single file again with these EXACT lines present, verbatim:

=== FILE: {module} ===
=== END ===

The path belongs ON the delimiter line. Do not put it in a `# comment` instead, and
do not wrap the file in ```python.
"""

BUILD_PROMPT_INREPO_MULTI = """Write the complete contents of ALL {file_count} Python files listed below for a larger project.

HARD RULES (each of these is checked by a deterministic gate -- there is no
credit for a plausible-looking violation)
{rules}

THE PROJECT AS IT STANDS (existing files may already be among these -- PRESERVE everything already in them that the spec does not tell you to change)
{existing}
{facts}
PROJECT GOAL
{goal}

CHUNK TO IMPLEMENT
name: {name}
spec: {spec}
must prove: {acceptance}
files to write: {file_list}

IMPLEMENTATION NOTES
{research}
{feedback}
WRITE EXACTLY THESE {file_count} FILES. Do not invent any other file or test file; any other path is refused by the sandbox.

Output EXACTLY this format and nothing else:

{file_blocks}
=== END ==="""

FORMAT_FEEDBACK_INREPO_MULTI = """
YOUR PREVIOUS ANSWER WAS DISCARDED WITHOUT BEING READ. The code may well have been
correct -- the problem is that it was not wrapped in the delimiters below, so the
harness could not tell where each file began and ended.

Do NOT rewrite the logic and do NOT diagnose a bug; there is no evidence of one.
Emit ALL {file_count} files again with these EXACT lines present, verbatim:

{file_headers}
=== END ===

Each path belongs ON its delimiter line. Do not put it in a `# comment` instead, and
do not wrap any file in ``` code fences.
"""

# The exact prefix run_build uses to reject an unparseable answer. Matched rather
# than re-typed so the failure and the feedback that answers it cannot drift.
NO_SECTIONS = "model produced no === FILE: === sections"

# --- splice variant ------------------------------------------------------------
#
# `project.splice_targets` (project-f/t44) names a module the caller wants
# edited one function at a time rather than rewritten whole -- the kanban local
# build adapter's answer to a chunk that only needs to fix one function inside a
# big file. BUILD_PROMPT/BUILD_PROMPT_INREPO both ask for a complete file, which
# is exactly the output a splice must never produce: it would either overwrite
# everything the file already had, or hand `write_transform` a whole module to
# search for a function inside, instead of the replacement to use. So a chunk
# whose module is a splice target gets this prompt instead, and never falls
# through to the whole-file path below.
SPLICE_PROMPT = """Rewrite ONLY the function(s) named below. This file already exists --
you are editing it in place, not creating it, so do not output the whole file and do
not repeat any function you were not asked to change.

HARD RULES (each of these is checked by a deterministic gate -- there is no
credit for a plausible-looking violation)
{rules}

THE FUNCTION'S CURRENT SOURCE, AND THE MODULE'S PUBLIC SIGNATURES
{context}
{facts}
PROJECT GOAL
{goal}

CHUNK TO IMPLEMENT
name: {name}
spec: {spec}
must prove: {acceptance}
file being edited: {module}
function(s) to replace: {qualnames}

IMPLEMENTATION NOTES
{research}
{feedback}
Output ONLY the complete replacement source for {qualnames}, as plain Python code.
No delimiters, no markdown fences, no commentary before or after, and no other
function, class or import block that already exists elsewhere in the file."""

SPLICE_SYSTEM = """You write a single replacement Python function, or a small group of
them, to be spliced into a file that already exists -- not the whole file. A
deterministic splicer reads your answer and replaces only the named function(s) with
it, so emit nothing else: no surrounding file, no markdown fence, no commentary, and
no `=== FILE ===` delimiter.

Implement every symbol the spec names, with the names and signatures given.
Correctness over cleverness. If part of the spec genuinely cannot be done with what
is available, `raise NotImplementedError` with a message saying what is missing --
never a stub, never a silent None or success flag, and never a plausible-looking
constant you are not certain of."""

# --- surgical patch variant ----------------------------------------------------
#
# Existing modules too large to rewrite verbatim are edited with symbol blocks that
# `llt.patch_ops` parses and applies. Same static-first layout as the prompts
# above: rules, facts and the module context lead, so the KV cache is reused
# across attempts; everything that changes per attempt sits at the tail.
PATCH_PROMPT = """Edit ONE Python file that already exists, using ONLY exact SEARCH/REPLACE blocks.
Do not output the whole file.

HARD RULES (each of these is checked by a deterministic gate -- there is no
credit for a plausible-looking violation)
{rules}

THE MODULE AS IT STANDS (signatures and current source of what you may edit)
{context}
{facts}
PROJECT GOAL
{goal}

CHUNK TO IMPLEMENT
name: {name}
spec: {spec}
must prove: {acceptance}
file being edited: {module}
symbols available to edit: {symbols}

IMPLEMENTATION NOTES
{research}
{feedback}
Output ONLY one or more SEARCH/REPLACE blocks for {module}, in this exact shape (copying the exact existing lines without line-number prefixes):

<<<<<<< SEARCH
<exact existing lines from {module} (include 2-4 lines of surrounding context so the match is unique)>
=======
<complete replacement lines with exact Python indentation>
>>>>>>> REPLACE

Emit only `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` blocks (do NOT wrap in markdown fences or legacy `ADD_IMPORT` / `ADD_AFTER` / `=== END ===` tags)."""

PATCH_SYSTEM = """You edit an existing Python file with surgical SEARCH/REPLACE blocks. A deterministic
harness applies your answer -- not a human and not a model -- so the SHAPE is part of
the task. Emit ONLY `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` blocks (the harness also accepts legacy `=== ADD_IMPORT: imports ===` / `=== REPLACE_IMPORTS ===` / `=== REPLACE: <qualname> ===` / `=== ADD_AFTER: <qualname> ===` / `=== END ===` blocks as fallback). No markdown
fences, no commentary, no whole-file rewrite, and never touch code the spec does
not require changing.

Implement every symbol the spec names, with the names and signatures given.
Correctness over cleverness. If part of the spec genuinely cannot be done with what
is available, `raise NotImplementedError` with a message saying what is missing --
never a stub, never a silent None or success flag."""

RETRY_FEEDBACK = """
THE PREVIOUS ATTEMPT FAILED VALIDATION. Fix it. This is the real output:

{failure}

DIAGNOSIS
{review}
{history}
Do not simply re-emit the previous file. If you cannot fix the real cause within
the HARD RULES, say so by raising NotImplementedError with the reason rather than
submitting the same code again.
"""

# Attempt N used to see only attempt N-1's failure, because `failure` and
# `diagnosis` were overwritten each pass. Run 3's chunk 3 cycled through three
# unrelated diagnoses -- fabricated address, missing `Decimal` import, wrong address
# length -- fixing one, revealing the next, and exhausting the budget without ever
# knowing it was going in circles.
HISTORY_BLOCK = """
ALREADY TRIED AND STILL FAILING (do not repeat these):
{items}
"""

# Worded as an INSTRUCTION, not as a value. Run 11 proved it has to be: the first
# wording ("the verified address from the constants you were given") read like a
# string literal, and the builder copied it into the docstring as the claimed
# return value. It still returned the correct address -- but a criterion the model
# can mistake for data is a criterion that will eventually be returned as data.
PLAN_ADDRESS_REDACTION = (
    "[REDACTED UNVERIFIED ADDRESS: look this value up in the VERIFIED CONSTANTS "
    "section of your prompt and use it; do not write an address that is not listed "
    "there, and do not quote this instruction anywhere in your code]"
)

REVIEW_PASS_PROMPT = """Review one chunk of a Python project that has just passed its tests.

CHUNK
name: {name}
spec: {spec}
must prove: {acceptance}

SOURCE
{source}

TEST RESULT
{result}

List only findings that would change the code: correctness bugs, silent failure
modes, missing edge-case coverage, or a value returned where an error belongs.
If the code is sound, say "No blocking findings." and stop.
Maximum 150 words. No praise, no restating the spec."""

REVIEW_FAIL_PROMPT = """A chunk of a Python project FAILED validation. Diagnose it.

CHUNK
name: {name}
spec: {spec}
must prove: {acceptance}

SOURCE
{source}

THE ACTUAL FAILURE (this is real output -- do not guess at it)
{result}

THE RULES THE FIX MUST OBEY (these are enforced by a deterministic gate)
{rules}

In at most 140 words state:
1. Two brief, distinct candidate hypotheses (H1, H2) for the failure (excluding any RETIRED HYPOTHESES listed above).
2. `Chosen hypothesis:` the single root cause that best fits the failure output.
3. `Specific fix:` the exact change that fixes it, WITHIN the rules above.

Your fix must be something the builder is allowed to do. Do not propose installing
a package, adding a dependency, or calling a network service -- none of those are
available, so a fix that needs one is not a fix. If the chunk genuinely cannot be
completed under these rules, say exactly that, starting your answer with
"INFEASIBLE:" and naming what it would require. That is a useful answer, not a
failure.

Do not rewrite the files. Do not suggest deleting or weakening the test to make
it pass -- if the test is wrong, say exactly why it is wrong."""

WRITABLE_BLOCK = """

WHAT THE BUILDER CAN CHANGE
The builder rewrites ONLY: {writable}. Every other file is read-only to it{read_only}.
A fix that edits any other file is not a fix the builder can make. Find the change
INSIDE {module} that makes the failing test pass -- for example a module-level call
that registers something the test looks up, or an import the test expects the module
to make. Only if no change to {module} can pass the test, answer INFEASIBLE."""
