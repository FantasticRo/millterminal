"""The packaged roster and how Roster.load() chooses between rosters."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from llt import config
from llt.config import Roster

PACKAGED = Path(config.__file__).resolve().parent / "default_roster.json"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.delenv("LLT_MODEL", raising=False)
    monkeypatch.delenv("LLT_CONTRACT", raising=False)
    monkeypatch.setattr(config, "ROSTER_PATH", tmp_path / "user" / "roster.json")


def test_packaged_roster_has_only_strict_and_no_network():
    data = json.loads(PACKAGED.read_text(encoding="utf-8"))
    assert list(data["contracts"]) == ["strict"]
    assert data["contract_profile"] == "strict"
    r = Roster.load()
    assert r.contract.name == "strict"
    assert r.contract.allow_network is False


def test_packaged_roster_has_no_chain_content():
    text = PACKAGED.read_text(encoding="utf-8").lower()
    for word in ("0x", "bsc", "pancake", "defi", "eth_", "blockchain"):
        assert word not in text


def test_one_model_for_every_model_stage():
    r = Roster.load()
    models = {s.model for s in r.stages.values() if not s.is_deterministic}
    assert len(models) == 1
    assert r.stage("validate").is_deterministic


def test_user_roster_wins_when_present(tmp_path):
    data = json.loads(PACKAGED.read_text(encoding="utf-8"))
    for spec in data["stages"].values():
        if spec.get("model"):
            spec["model"] = "user-model"
    config.ROSTER_PATH.parent.mkdir(parents=True)
    config.ROSTER_PATH.write_text(json.dumps(data), encoding="utf-8")
    assert Roster.load().stage("build").model == "user-model"


def test_llt_model_replaces_packaged_models_only(monkeypatch):
    monkeypatch.setenv("LLT_MODEL", "my/model")
    r = Roster.load()
    assert r.stage("build").model == "my/model"
    assert r.stage("review").model == "my/model"
    assert r.stage("validate").model is None


def test_llt_model_does_not_touch_user_roster(monkeypatch):
    data = json.loads(PACKAGED.read_text(encoding="utf-8"))
    config.ROSTER_PATH.parent.mkdir(parents=True)
    config.ROSTER_PATH.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("LLT_MODEL", "my/model")
    assert Roster.load().stage("build").model != "my/model"


def test_explicit_path_wins_and_is_not_modified(monkeypatch, tmp_path):
    monkeypatch.setenv("LLT_MODEL", "my/model")
    data = json.loads(PACKAGED.read_text(encoding="utf-8"))
    for spec in data["stages"].values():
        if spec.get("model"):
            spec["model"] = "explicit-model"
    p = tmp_path / "mine.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    before = p.read_bytes()
    assert Roster.load(p).stage("build").model == "explicit-model"
    assert p.read_bytes() == before
