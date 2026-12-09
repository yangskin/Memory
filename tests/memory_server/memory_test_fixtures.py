"""Shared fixtures for the Memory server unit tests."""
from __future__ import annotations

import json
from pathlib import Path

import pytest


def enable_embeddings(repo: Path) -> None:
    config_path = repo / ".ai-memory/config.json"
    payload = json.loads(config_path.read_text(encoding="utf-8"))
    payload["embeddings"] = {"enabled": True, "provider": "deterministic-hash"}
    config_path.write_text(json.dumps(payload), encoding="utf-8")


def bootstrap_seed_workspace(tmp_path: Path) -> object:
    from servers.memory_server.memory_config import load_config

    (tmp_path / "memory-bank").mkdir()
    (tmp_path / ".ai-memory").mkdir()
    (tmp_path / ".ai-memory" / "config.json").write_text(
        json.dumps({"allowed_roots": ["memory-bank"]}), encoding="utf-8"
    )
    (tmp_path / "memory-bank" / "seed.md").write_text("# seed\n", encoding="utf-8")
    return load_config(tmp_path)


@pytest.fixture(autouse=True)
def disable_document_llm(monkeypatch):
    from servers.memory_server import memory_key_documents as mkd
    monkeypatch.setattr(
        mkd,
        "_maybe_build_llm_client",
        lambda: (None, {"ok": False, "error": "llm_unavailable", "message": "disabled in test"}),
    )


def write_utf8_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
