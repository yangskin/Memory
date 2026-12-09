"""固定命令契约：完整生命周期的结果码、状态、版本、epoch 与执行者身份。"""
from __future__ import annotations


from memory_hub.domain.tasks import TaskCommandError, parse_command
from memory_hub.tasks.commands import execute_command
from task_command_cases import SCRIPT, command_outcome, session_factory


EXPECTED = [
    ("ok", "open", 1, 0, "PC-A"),
    ("ok", "open", 1, 0, "PC-A"),
    ("error", 422, "link_cycle"),
    ("error", 422, "link_target_not_found"),
    ("error", 409, "task_exists"),
    ("ok", "open", 1, 0, "PC-A"),
    ("error", 422, "invalid_input"),
    ("error", 409, "invalid_attempt_state"),
    ("ok", "open", 2, 1, "PC-A-dispatch"),
    ("error", 409, "assignment_in_progress"),
    ("error", 403, "assignment_forbidden"),
    ("error", 409, "version_conflict"),
    ("ok", "active", 3, 1, "PC-B"),
    ("ok", "active", 3, 1, "PC-B"),
    ("ok", "blocked", 4, 1, "PC-B"),
    ("ok", "blocked", 4, 1, "PC-B"),
    ("error", 409, "invalid_task_state"),
    ("ok", "active", 5, 1, "PC-B"),
    ("ok", "review", 6, 1, "PC-B"),
    ("error", 409, "reviewer_conflict"),
    ("ok", "active", 7, 1, "PC-A-dispatch"),
    ("ok", "open", 8, 2, "PC-A"),
    ("error", 409, "assignment_epoch_conflict"),
    ("ok", "open", 9, 2, "PC-C"),
    ("ok", "open", 10, 3, "PC-A"),
    ("ok", "active", 11, 3, "PC-C"),
    ("ok", "review", 12, 3, "PC-C"),
    ("ok", "done", 13, 3, "PC-A"),
    ("error", 409, "invalid_task_state"),
    ("ok", "cancelled", 2, 0, "PC-A"),
    ("error", 409, "invalid_task_state"),
    ("error", 404, "task_not_found"),
]


def test_command_service_matches_fixed_contract(session_factory):
    for index, ((device, raw), expected) in enumerate(zip(SCRIPT, EXPECTED, strict=True)):
        body = {"command_id": f"c{index}", **raw}
        try:
            with session_factory() as session:
                real = command_outcome(execute_command(session, "project", device, parse_command(body)))
        except TaskCommandError as exc:
            real = ("error", exc.status, exc.code)
        assert real == expected, (index, raw)
    with session_factory() as session:
        replay = execute_command(session, "project", "PC-A", parse_command({"command_id": "c0", **SCRIPT[0][1]}))
    assert replay["idempotent"]
    assert command_outcome(replay) == EXPECTED[0]
    assert replay["task"]["state"] == "done"
    assert replay["task"]["version"] == 13
