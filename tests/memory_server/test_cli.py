from __future__ import annotations

import json
import sys
from io import BytesIO
from io import StringIO
from pathlib import Path

import pytest

from servers.memory_server import cli


def _run(monkeypatch: pytest.MonkeyPatch, repo: Path, *args: str) -> tuple[int, dict]:
    buf = StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    code = cli.main(["--root", str(repo), *args])
    monkeypatch.undo()
    payload = json.loads(buf.getvalue())
    return code, payload


def test_cli_health(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    code, payload = _run(monkeypatch, repo, "health")
    assert code == 0
    assert payload["ok"] is True


def test_cli_task_status_reads_persisted_checkpoint_and_no_body(monkeypatch, repo):
    from servers.memory_server.memory_config import load_config
    from servers.memory_server.memory_task_context import begin_or_resolve_task, mark_task_checkpoint
    config = load_config(repo)
    task = begin_or_resolve_task(config, agent_id='test', user_goal='private-goal-do-not-print')
    assert task['ok']
    assert mark_task_checkpoint(config, task['context_token'], 'task_done')['ok']
    monkeypatch.setattr(cli, 'get_current_user', lambda root: task['user'])
    code, result = _run(monkeypatch, repo, 'task-status', '--task-id', task['task_id'])
    assert code == 0 and result['task']['last_phase'] == 'task_done'
    assert result['task']['status'] == 'completed' and result['task']['completed_at']
    assert set(result['task']) == {'task_id', 'status', 'last_phase', 'last_checkpoint_at', 'completed_at', 'updated_at'}
    monkeypatch.setattr(cli, 'get_current_user', lambda root: 'another-user')
    code, result = _run(monkeypatch, repo, 'task-status', '--task-id', task['task_id'])
    assert code == 1 and result['error'] == 'task_not_found'


def test_cli_local_only_is_explicit_and_limited(monkeypatch, repo):
    code, result = _run(monkeypatch, repo, '--local-only', 'retrieve-context', '--query', 'fixture')
    assert code == 0 and result['config_mode'] == 'local_only'
    code, result = _run(monkeypatch, repo, '--local-only', 'worker-once')
    assert code == 1 and result['error'] == 'invalid_local_only_command'


@pytest.mark.parametrize("command,backend", [
    ("retrieve-context", "memory_retrieve_context"),
    ("important-memories", "memory_get_important_memories"),
])
@pytest.mark.parametrize("explicit", [False, True])
def test_cli_retrieval_forwards_filters_to_its_own_backend(monkeypatch, repo, command, backend, explicit):
    values = {
        "query": "冰", "user": "Alice", "task_id": "T", "branch": "dev",
        "include_scopes": ["personal", "project_shared"], "include_statuses": ["raw"],
        "preferred_tags": ["mcp", "build"], "window_start": "2026-01-01", "window_end": "2026-02-02",
        "system_area": "sound", "asset_paths": ["/A"], "map_names": ["M"], "plugin_names": ["P"],
        "module_names": ["Mod"], "class_names": ["C"], "blueprint_paths": ["/BP"],
        "top_k": 8, "max_chars": 100, "max_tokens": 20, "max_items": 3,
        "facet_mode": "boost", "ranking_version": "v1",
    }
    argv = []
    if explicit:
        for key, value in values.items():
            argv.extend(["--" + key.replace("_", "-"), ",".join(value) if isinstance(value, list) else str(value)])
        expected = values
    else:
        expected = dict.fromkeys(values)
        expected.update(facet_mode="hard", ranking_version="v2")

    def capture(config, **filters):
        assert config.repo_root == repo
        return {"ok": True, "filters": filters}

    monkeypatch.setattr(cli, backend, capture)
    code, result = _run(monkeypatch, repo, command, *argv)
    assert code == 0
    assert result["filters"] == expected


def test_cli_guard(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    code, payload = _run(monkeypatch, repo, "guard")
    assert code == 0
    assert payload["ok"] is True


def test_cli_backup(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    code, payload = _run(
        monkeypatch,
        repo,
        "backup",
        "--path",
        "memory-bank/notes.md",
        "--reason",
        "cli test",
    )
    assert code == 0
    assert payload["ok"] is True
    assert len(payload["backups"]) == 1


def test_cli_rebuild_index(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    code, payload = _run(monkeypatch, repo, "rebuild-index")
    assert code == 0
    assert payload["ok"] is True
    assert (repo / ".ai-memory/search.db").exists()


def test_cli_compile_runtime_digest(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    code, payload = _run(monkeypatch, repo, "compile", "--target", "runtime_digest")
    assert code == 0
    assert payload["ok"] is True
    assert "path" in payload


def test_cli_invalid_target_returns_exit_1(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    code, payload = _run(monkeypatch, repo, "compile", "--target", "bogus_target")
    assert code == 1
    assert payload["ok"] is False
    assert payload["error"] == "invalid_input"


def test_cli_archive_unknown_record(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    code, payload = _run(
        monkeypatch,
        repo,
        "archive",
        "rec_does_not_exist",
        "--reason",
        "cli archive test",
    )
    assert code == 1
    assert payload["ok"] is False


def test_cli_pretty_output(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    buf = StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    code = cli.main(["--root", str(repo), "--pretty", "health"])
    monkeypatch.undo()
    assert code == 0
    text = buf.getvalue()
    # pretty mode → indent=2 produces multi-line JSON
    assert "\n  " in text


def test_cli_emit_falls_back_when_stdout_encoding_rejects_unicode(monkeypatch: pytest.MonkeyPatch) -> None:
    class _LegacyStdout:
        def __init__(self) -> None:
            self.buffer = BytesIO()

        def write(self, text: str) -> int:
            text.encode("gbk")
            return len(text)

        def flush(self) -> None:
            pass

    fake = _LegacyStdout()
    monkeypatch.setattr(sys, "stdout", fake)

    code = cli._emit({"ok": True, "message": "✅ done"}, pretty=False)

    assert code == 0
    assert b"\xe2\x9c\x85 done" in fake.buffer.getvalue()


def test_cli_snapshot_rebuild(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    code, payload = _run(monkeypatch, repo, "snapshot-rebuild")
    assert code == 0
    assert payload["ok"] is True
