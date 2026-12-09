from __future__ import annotations

from pathlib import Path
import pytest

from servers.memory_server.memory_config import load_config
from servers.memory_server.memory_reader import memory_get
from servers.memory_server.memory_frontmatter import PACK_HEADER, render_record_markdown, render_record_pack_entry


def test_path_traversal_rejected(repo: Path) -> None:
    config = load_config(repo)
    result = memory_get(config, "../outside.md")
    assert result["ok"] is False
    assert result["error"] == "path_not_allowed"


def test_memory_get_line_range(repo: Path) -> None:
    config = load_config(repo)
    result = memory_get(config, "memory-bank/notes.md", start_line=2, end_line=3)
    assert result["ok"] is True
    assert result["content"] == "line2\nline3\n"
    assert result["start_line"] == 2
    assert result["end_line"] == 3


def test_record_get_validates_standalone_id_and_path(repo: Path) -> None:
    config = load_config(repo)
    path = "memory-bank/old.md"
    (repo / path).write_text(render_record_markdown({"id": "one"}, "A reference to two"), encoding="utf-8")
    assert memory_get(config, path, record_id="two")["error"] == "record_not_found"
    assert memory_get(config, path, record_id="one")["content"] == "A reference to two"
    assert memory_get(config, "../outside.md", record_id="one")["error"] == "path_not_allowed"


@pytest.mark.parametrize("damage", ["header", "end", "duplicate", "unclosed"])
def test_ambiguous_pack_cannot_verify_a_record(repo: Path, damage: str) -> None:
    metadata = {"id": "one", "schema_version": "2.0", "record_kind": "decision"}
    entry = render_record_pack_entry("one", render_record_markdown(metadata, "reason"))
    if damage == "header":
        entry = entry.replace("id: one", "id: two")
    elif damage == "end":
        entry = entry.replace("/memory-record-pack-entry id=one", "/memory-record-pack-entry id=two")
    elif damage == "duplicate":
        entry += entry
    else:
        entry = entry.split("<!-- /")[0]
    path = "memory-bank/corrupt.md"
    (repo / path).write_text(PACK_HEADER + "\n" + entry, encoding="utf-8")
    assert memory_get(load_config(repo), path, record_id="one")["error"] == "invalid_record"


def test_historical_pack_with_quoted_markers_and_unrelated_duplicate(repo: Path) -> None:
    def entry(rid, body):
        metadata = {"id": rid, "schema_version": "2.0", "record_kind": "decision"}
        return render_record_pack_entry(rid, render_record_markdown(metadata, body))
    quoted = "Example\n\n```md\n<!-- memory-record-pack-entry id=example -->\n<!-- /memory-record-pack-entry id=example -->\n```"
    old = entry("old", "previous decision")
    path = "memory-bank/historical.md"
    (repo / path).write_text(PACK_HEADER + "\n" + old + old + entry("new", quoted), encoding="utf-8")
    cfg = load_config(repo)
    assert memory_get(cfg, path, record_id="new")["content"] == quoted
    assert memory_get(cfg, path, record_id="example")["error"] == "record_not_found"
    assert memory_get(cfg, path, record_id="old")["error"] == "invalid_record"
