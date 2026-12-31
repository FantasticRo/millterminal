"""Context lookup against fake local servers, and the build limits derived from it."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from llt.context_size import FALLBACK_CONTEXT, build_budget, loaded_context


@pytest.fixture()
def serve(monkeypatch):
    monkeypatch.delenv("LLT_CONTEXT_TOKENS", raising=False)
    servers = []

    def start(routes):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200 if self.path in routes else 404)
                self.end_headers()
                self.wfile.write(json.dumps(routes.get(self.path, {})).encode())

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}/v1"

    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def _lms(**row):
    return {"/api/v0/models": {"data": [{"id": "other", "loaded_context_length": 999},
                                        {"id": "m", **row}]}}


def test_lm_studio_loaded_size_is_used(serve):
    assert loaded_context(serve(_lms(loaded_context_length=16384, max_context_length=262144)), "m") == 16384


def test_model_maximum_is_never_mistaken_for_the_loaded_size(serve):
    assert loaded_context(serve(_lms(max_context_length=262144)), "m") == FALLBACK_CONTEXT


def test_llama_cpp_props_are_used(serve):
    url = serve({"/props": {"default_generation_settings": {"n_ctx": 32768}}})
    assert loaded_context(url, "m") == 32768


def test_unknown_server_falls_back(serve):
    assert loaded_context(serve({}), "m") == FALLBACK_CONTEXT
    assert loaded_context("http://127.0.0.1:9/v1", "m") == FALLBACK_CONTEXT


def test_override_wins_and_bad_values_are_ignored(serve, monkeypatch):
    url = serve(_lms(loaded_context_length=16384))
    monkeypatch.setenv("LLT_CONTEXT_TOKENS", "50000")
    assert loaded_context(url, "m") == 50000
    for bad in ("lots", "-5", "0"):
        monkeypatch.setenv("LLT_CONTEXT_TOKENS", bad)
        assert loaded_context(url, "m") == 16384


@pytest.mark.parametrize("context, chars, want", [
    (100000, 3000, (16000, 6000)),   # plenty of room: the roster's own limits
    (16384, 3000, (11032, 4096)),
    (8192, 3000, (3936, 3000)),
    (8192, 12000, (936, 3000)),
    (8192, 15000, (0, 3000)),        # no useful room left: skip thinking
])
def test_build_budget(context, chars, want):
    assert build_budget(context, chars, 16000, 6000) == want


@pytest.mark.parametrize("context", [8192, 12000, 16384, 32768, 100000])
@pytest.mark.parametrize("chars", [0, 6000, 12000])
def test_limits_always_fit_the_context(context, chars):
    think, answer = build_budget(context, chars, 16000, 6000)
    assert chars // 3 + think + answer <= context


def test_small_and_missing_limits_are_kept():
    assert build_budget(100000, 0, None, 500) == (0, 500)
    assert build_budget(100000, 0, 9000, None) == (9000, None)
