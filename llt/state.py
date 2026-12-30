#!/usr/bin/env python3
"""The run spine: what the loop is building, how far it got, and what happened.

Kept in SQLite rather than in memory because a build loop is long-running and the
interesting question is usually asked after something went wrong -- "why is chunk 4
blocked?" is answerable from the events table hours later, and not at all from a
process that has exited. It also means the TUI can be closed and reopened without
losing a run.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from .config import STATE_DB

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    goal        TEXT    NOT NULL,
    project     TEXT    NOT NULL,
    policy      TEXT    NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'planning',
    created_at  REAL    NOT NULL,
    finished_at REAL
);

CREATE TABLE IF NOT EXISTS chunks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    idx         INTEGER NOT NULL,
    name        TEXT    NOT NULL,
    spec        TEXT    NOT NULL,
    acceptance  TEXT    NOT NULL DEFAULT '',
    module      TEXT    NOT NULL DEFAULT '',
    status      TEXT    NOT NULL DEFAULT 'pending',
    attempts    INTEGER NOT NULL DEFAULT 0,
    research    TEXT    NOT NULL DEFAULT '',
    review      TEXT    NOT NULL DEFAULT '',
    last_error  TEXT    NOT NULL DEFAULT '',
    sealed_at   REAL,
    UNIQUE(run_id, idx)
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER NOT NULL,
    chunk_id    INTEGER,
    stage       TEXT    NOT NULL,
    status      TEXT    NOT NULL,
    model       TEXT    NOT NULL DEFAULT '',
    seconds     REAL    NOT NULL DEFAULT 0,
    swap_s      REAL    NOT NULL DEFAULT 0,
    detail      TEXT    NOT NULL DEFAULT '',
    created_at  REAL    NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_events_run   ON events(run_id, id);
CREATE INDEX IF NOT EXISTS ix_chunks_run   ON chunks(run_id, idx);

-- Every model call, verbatim, with what it cost and what became of it.
--
-- The point of storing the prompt in SQLite rather than only as a markdown sidecar
-- is `outcome`: a prompt is only good or bad relative to what happened next. "Show
-- me the build prompts whose chunk went on to seal, next to the ones that blocked"
-- is the question that actually improves a stage, and it is a join, not a grep.
--
-- `reasoning_tokens` is here because it is the number that has twice explained a
-- broken stage: gemma spending 3997/4000 on thought at plan, deepseek spending
-- 2496/2500 at review. Neither was visible from the text of the answer.
CREATE TABLE IF NOT EXISTS calls (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         INTEGER NOT NULL,
    chunk_id       INTEGER,
    stage          TEXT    NOT NULL,
    attempt        INTEGER NOT NULL DEFAULT 0,
    role           TEXT    NOT NULL DEFAULT '',
    model          TEXT    NOT NULL DEFAULT '',
    prompt         TEXT    NOT NULL DEFAULT '',
    output         TEXT    NOT NULL DEFAULT '',
    seconds        REAL    NOT NULL DEFAULT 0,
    prompt_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens  INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    -- local_llm's explicit 'NO CONTENT returned' marker. Authoritative: a
    -- runaway can leave a few stray tokens, so arithmetic alone misses it.
    no_content     INTEGER NOT NULL DEFAULT 0,
    ok             INTEGER NOT NULL DEFAULT 1,
    outcome        TEXT    NOT NULL DEFAULT '',
    created_at     REAL    NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_calls_run   ON calls(run_id, id);
CREATE INDEX IF NOT EXISTS ix_calls_stage ON calls(stage, id);
CREATE INDEX IF NOT EXISTS ix_calls_chunk ON calls(chunk_id, id);
"""


@dataclass
class Chunk:
    id: int
    idx: int
    name: str
    spec: str
    acceptance: str
    module: str
    status: str
    attempts: int
    research: str = ""
    review: str = ""
    last_error: str = ""

    @property
    def done(self) -> bool:
        return self.status in ("sealed", "blocked")


class Store:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or STATE_DB)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the engine runs stages in worker threads via
        # asyncio.to_thread while the Textual UI reads from the event loop thread.
        # All writes go through _write() under SQLite's own locking.
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.commit()

    def _migrate(self) -> None:
        """Additive column migrations for databases created by an earlier version.

        Kept as plain ALTERs rather than a version table: every one of these is a
        nullable column with a sensible absence, so applying them to any generation
        of the file is safe and re-running them is a no-op.
        """
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(runs)")}
        for col in ("contract TEXT NOT NULL DEFAULT ''",
                    "source_hash TEXT NOT NULL DEFAULT ''"):
            name = col.split()[0]
            if name not in have:
                self.db.execute(f"ALTER TABLE runs ADD COLUMN {col}")

    def close(self) -> None:
        self.db.close()

    def _write(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        cur = self.db.execute(sql, args)
        self.db.commit()
        return cur

    # -- runs --------------------------------------------------------------

    def create_run(
        self, goal: str, project: str, policy: str,
        contract: str = "", source_hash: str = "",
    ) -> int:
        """Record a run.

        `contract` and `source_hash` exist because run 4 was diagnosed by forensics:
        it had silently executed pre-change code from a long-lived process, and the
        only way to prove it was to diff a stored prompt against the source on disk.
        Storing both makes that a lookup instead of an investigation.
        """
        cur = self._write(
            "INSERT INTO runs (goal, project, policy, created_at, contract, source_hash)"
            " VALUES (?,?,?,?,?,?)",
            (goal, project, policy, time.time(), contract, source_hash),
        )
        return int(cur.lastrowid)

    def set_run_status(self, run_id: int, status: str) -> None:
        finished = time.time() if status in ("done", "stopped", "failed") else None
        self._write(
            "UPDATE runs SET status=?, finished_at=COALESCE(?, finished_at) WHERE id=?",
            (status, finished, run_id),
        )

    def get_run(self, run_id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()

    def latest_run(self) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()

    def runs(self, limit: int = 20) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()

    # -- chunks ------------------------------------------------------------

    def add_chunks(self, run_id: int, specs: list[dict]) -> list[Chunk]:
        for i, s in enumerate(specs, start=1):
            self._write(
                "INSERT OR REPLACE INTO chunks (run_id, idx, name, spec, acceptance, module) "
                "VALUES (?,?,?,?,?,?)",
                (
                    run_id, i,
                    str(s.get("name") or f"chunk {i}")[:120],
                    str(s.get("spec") or "").strip(),
                    str(s.get("acceptance") or "").strip(),
                    str(s.get("module") or "").strip(),
                ),
            )
        return self.chunks(run_id)

    def chunks(self, run_id: int) -> list[Chunk]:
        rows = self.db.execute(
            "SELECT * FROM chunks WHERE run_id=? ORDER BY idx", (run_id,)
        ).fetchall()
        return [
            Chunk(
                id=r["id"], idx=r["idx"], name=r["name"], spec=r["spec"],
                acceptance=r["acceptance"], module=r["module"], status=r["status"],
                attempts=r["attempts"], research=r["research"], review=r["review"],
                last_error=r["last_error"],
            )
            for r in rows
        ]

    def next_chunk(self, run_id: int) -> Chunk | None:
        """The first chunk not yet sealed or blocked. Order is the plan's order:
        a chunk may depend on the one before it, so we never skip ahead."""
        for c in self.chunks(run_id):
            if not c.done:
                return c
        return None

    def update_chunk(self, chunk_id: int, **fields) -> None:
        if not fields:
            return
        allowed = {
            "status", "attempts", "research", "review", "last_error",
            "module", "sealed_at", "spec", "acceptance",
        }
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"cannot update chunk fields: {sorted(bad)}")
        cols = ", ".join(f"{k}=?" for k in fields)
        self._write(f"UPDATE chunks SET {cols} WHERE id=?", (*fields.values(), chunk_id))

    def seal_chunk(self, chunk_id: int) -> None:
        self.update_chunk(chunk_id, status="sealed", sealed_at=time.time(), last_error="")

    # -- events ------------------------------------------------------------

    def log(
        self, run_id: int, stage: str, status: str, *,
        chunk_id: int | None = None, model: str = "", seconds: float = 0.0,
        swap_s: float = 0.0, detail: str = "",
    ) -> None:
        self._write(
            "INSERT INTO events (run_id, chunk_id, stage, status, model, seconds, swap_s, detail, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (run_id, chunk_id, stage, status, model, seconds, swap_s, detail[:8000], time.time()),
        )

    def events(self, run_id: int, limit: int = 200) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM events WHERE run_id=? ORDER BY id DESC LIMIT ?", (run_id, limit)
        ).fetchall()

    def chunk_events(self, chunk_id: int) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM events WHERE chunk_id=? ORDER BY id", (chunk_id,)
        ).fetchall()

    # -- prompt/result log -------------------------------------------------

    def log_call(
        self, run_id: int, stage: str, *, prompt: str, output: str,
        chunk_id: int | None = None, attempt: int = 0, role: str = "", model: str = "",
        seconds: float = 0.0, prompt_tokens: int = 0, output_tokens: int = 0,
        reasoning_tokens: int = 0, no_content: bool = False, ok: bool = True,
    ) -> int:
        """Record one model call verbatim. Prompts and outputs are stored whole --
        truncating them would defeat the purpose, and they are a few KB each."""
        cur = self._write(
            "INSERT INTO calls (run_id, chunk_id, stage, attempt, role, model, prompt, "
            "output, seconds, prompt_tokens, output_tokens, reasoning_tokens, no_content, "
            "ok, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, chunk_id, stage, attempt, role, model, prompt, output, seconds,
             prompt_tokens, output_tokens, reasoning_tokens, int(no_content),
             int(ok), time.time()),
        )
        return int(cur.lastrowid)

    def set_call_outcome(self, chunk_id: int, outcome: str) -> None:
        """Stamp every call for a chunk with what became of it.

        Called once the chunk seals or blocks, which is the only moment the answer
        is known. Without it the prompt log is a pile of text with no signal.
        """
        self._write(
            "UPDATE calls SET outcome=? WHERE chunk_id=? AND outcome=''",
            (outcome, chunk_id),
        )

    def last_call(self, stage: str | None = None, run_id: int | None = None) -> sqlite3.Row | None:
        """The most recent call, optionally for one stage. The default view."""
        sql = "SELECT * FROM calls WHERE 1=1"
        args: list = []
        if stage:
            sql += " AND stage=?"
            args.append(stage)
        if run_id:
            sql += " AND run_id=?"
            args.append(run_id)
        sql += " ORDER BY id DESC LIMIT 1"
        return self.db.execute(sql, tuple(args)).fetchone()

    def calls(
        self, stage: str | None = None, run_id: int | None = None,
        outcome: str | None = None, limit: int = 50,
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM calls WHERE 1=1"
        args: list = []
        for col, val in (("stage", stage), ("run_id", run_id), ("outcome", outcome)):
            if val is not None:
                sql += f" AND {col}=?"
                args.append(val)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return self.db.execute(sql, tuple(args)).fetchall()

    def stage_stats(self, run_id: int | None = None) -> list[sqlite3.Row]:
        """Per-stage economics: latency, prompt growth, and how much of each
        answer was thinking rather than output. This is the tuning table."""
        where = "WHERE run_id=?" if run_id else ""
        args = (run_id,) if run_id else ()
        return self.db.execute(f"""
            SELECT stage,
                   COUNT(*)                              AS n,
                   ROUND(AVG(seconds), 1)                AS avg_s,
                   ROUND(MAX(seconds), 1)                AS max_s,
                   ROUND(AVG(prompt_tokens))             AS avg_prompt,
                   ROUND(MAX(prompt_tokens))             AS max_prompt,
                   ROUND(AVG(output_tokens))             AS avg_out,
                   ROUND(AVG(reasoning_tokens))          AS avg_reasoning,
                   SUM(no_content)                       AS runaways,
                   SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END) AS failures,
                   ROUND(SUM(seconds))                   AS total_s
            FROM calls {where}
            GROUP BY stage ORDER BY total_s DESC
        """, args).fetchall()

    def outcome_stats(self, run_id: int | None = None) -> list[sqlite3.Row]:
        """Which stages' calls preceded a sealed chunk versus a blocked one."""
        where = "WHERE outcome != ''" + (" AND run_id=?" if run_id else "")
        args = (run_id,) if run_id else ()
        return self.db.execute(f"""
            SELECT stage, outcome, COUNT(*) n, ROUND(AVG(seconds),1) avg_s,
                   ROUND(AVG(prompt_tokens)) avg_prompt
            FROM calls {where}
            GROUP BY stage, outcome ORDER BY stage, outcome
        """, args).fetchall()

    # -- reporting ---------------------------------------------------------

    def progress(self, run_id: int) -> dict:
        chunks = self.chunks(run_id)
        by = {}
        for c in chunks:
            by[c.status] = by.get(c.status, 0) + 1
        totals = self.db.execute(
            "SELECT COALESCE(SUM(seconds),0) s, COALESCE(SUM(swap_s),0) w FROM events WHERE run_id=?",
            (run_id,),
        ).fetchone()
        return {
            "total": len(chunks),
            "sealed": by.get("sealed", 0),
            "blocked": by.get("blocked", 0),
            "pending": by.get("pending", 0),
            "model_seconds": float(totals["s"] or 0),
            "swap_seconds": float(totals["w"] or 0),
        }

    def export(self, run_id: int) -> str:
        run = self.get_run(run_id)
        return json.dumps(
            {
                "run": dict(run) if run else None,
                "chunks": [c.__dict__ for c in self.chunks(run_id)],
                "progress": self.progress(run_id),
            },
            indent=2,
            default=str,
        )
