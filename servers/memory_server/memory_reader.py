from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256

from .memory_config import MemoryConfig
from .memory_events import get_current_user
from .memory_frontmatter import parse_record_markdown
from .memory_git_merge import read_pack
from .memory_paths import PathManager, PathSecurityError, resolve_user_path
from .memory_record_io import safe_read_text
from .memory_result import error_result, ok_result


def _count_lines(text: str) -> int:
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def _record_page(text: str, path: str, record_id: str, start: int, end: int | None,
                 column: int, max_chars: int | None) -> dict:
    """Select by identity before applying the MCP transport budget."""
    try:
        if text.startswith("---\n"):
            metadata, content = parse_record_markdown(text)
            body = content if metadata.get("id") == record_id else None
        else:
            entry = read_pack(text, unique_id=record_id).get(record_id)
            body = entry.body if entry is not None else None
            if entry is not None:
                metadata = entry.metadata
    except ValueError as exc:
        return error_result("invalid_record", str(exc))
    if body is None:
        return error_result("record_not_found", "requested ID is absent from the selected path")
    body = body.strip()
    # A small page also fits the JSON/token budget for CJK and escaped text.
    limit = min(1200, max_chars) if max_chars is not None else 1200
    lines = body.splitlines(keepends=True) or [""]
    if not (1 <= start <= len(lines)) or (end is not None and end < start) or limit < 1:
        return error_result("invalid_input", "invalid record page range or size")
    if column < 0 or (column and column >= len(lines[start - 1])):
        return error_result("invalid_input", "invalid column in record line")
    line, offset = start, column
    parts = []
    while line <= min(end or len(lines), len(lines)) and limit:
        rest = lines[line - 1][offset:]
        if parts and len(rest) > limit:
            break
        chunk = rest[:limit]
        parts.append(chunk)
        limit -= len(chunk)
        if len(chunk) < len(rest):
            offset += len(chunk)
            break
        line, offset = line + 1, 0
    return ok_result("record page", path=path, record_id=record_id,
                     record_author=metadata.get("author"), record_task_id=metadata.get("task_id"),
                     body_sha256=sha256(body.encode("utf-8")).hexdigest(), content="".join(parts),
                     start_line=start, start_column=column, end_line=line if offset else line - 1,
                     next_line=line if line <= len(lines) else None, next_column=offset, truncated=False)


def memory_get(
    config: MemoryConfig,
    path: str,
    *,
    start_line: int | None = None,
    end_line: int | None = None,
    max_chars: int | None = None,
    record_id: str | None = None,
    start_column: int = 0,
) -> dict:
    manager = PathManager(config)

    # user_scoped 路径重定向：多人安全策略始终开启。
    effective_path = path
    if config.multi_user and config.multi_user.user_scoped_paths:
        normalized = path.replace("\\", "/").strip("/")
        for scoped in config.multi_user.user_scoped_paths:
            scoped_norm = scoped.replace("\\", "/").strip("/")
            if scoped_norm == normalized or normalized.endswith(scoped_norm):
                current_user = get_current_user(config.repo_root)
                if current_user and current_user != "unknown":
                    effective_path = resolve_user_path(config, path, current_user)
                break

    virtual_text = None
    redirects = []
    try:
        resolved = manager.resolve(effective_path, must_exist=True, must_be_file=True)
    except PathSecurityError as exc:
        return error_result("path_not_allowed", str(exc))
    except FileNotFoundError as exc:
        try:
            from .memory_pack_migration import read_migrated_path
            absent = manager.resolve(effective_path, must_exist=False, must_be_file=False)
            alias = read_migrated_path(config, manager.to_repo_relative(absent), unique_id=record_id)
            if alias is None:
                return error_result("not_found", str(exc))
            virtual_text, redirects = alias
            resolved = manager.resolve(redirects[0], must_exist=True, must_be_file=True)
        except (OSError, ValueError, PathSecurityError) as alias_exc:
            return error_result("record_alias_failed", str(alias_exc))
    except IsADirectoryError as exc:
        return error_result("invalid_path", str(exc))

    if start_column and record_id is None:
        return error_result("invalid_input", "start_column requires record_id")
    text = virtual_text if virtual_text is not None else safe_read_text(resolved, errors="strict" if record_id is not None else "replace")
    if record_id is not None:
        return _record_page(text, effective_path if redirects else manager.to_repo_relative(resolved),
                            record_id, 1 if start_line is None else start_line, end_line, start_column, max_chars)
    lines = text.splitlines(keepends=True)
    total_lines = len(lines)

    if total_lines == 0:
        return ok_result(
            "file is empty",
            path=manager.to_repo_relative(resolved),
            content="",
            start_line=1,
            end_line=0,
            truncated=False,
            meta={
                "size": resolved.stat().st_size,
                "mtime": datetime.fromtimestamp(resolved.stat().st_mtime, tz=timezone.utc).isoformat(),
            },
        )

    actual_start = start_line if start_line is not None else 1
    actual_end = end_line if end_line is not None else total_lines

    if actual_start < 1:
        return error_result("invalid_input", "start_line must be >= 1")
    if actual_end < actual_start:
        return error_result("invalid_input", "end_line must be >= start_line")

    actual_start = min(actual_start, total_lines)
    actual_end = min(actual_end, total_lines)
    selected = "".join(lines[actual_start - 1 : actual_end])

    truncated = False
    if max_chars is not None:
        if max_chars < 0:
            return error_result("invalid_input", "max_chars must be >= 0")
        if len(selected) > max_chars:
            selected = selected[:max_chars]
            truncated = True
            included_lines = _count_lines(selected)
            actual_end = actual_start + max(0, included_lines - 1)

    stat = resolved.stat()
    return ok_result(
        "read completed",
        path=effective_path if redirects else manager.to_repo_relative(resolved),
        **({"resolved_paths": redirects, "migrated": True} if redirects else {}),
        content=selected,
        start_line=actual_start,
        end_line=actual_end,
        truncated=truncated,
        meta={
            "size": len(text.encode("utf-8")) if redirects else stat.st_size,
            "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
        },
    )
