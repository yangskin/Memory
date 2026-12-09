#!/usr/bin/env python3
"""Fail when the publishable source tree contains private project material.

The check intentionally scans both tracked files and source-like untracked files.
Local credentials and runtime state are skipped for content inspection, but fail
the check if Git tracks them.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LOCAL_ONLY_NAMES = {"llm_config.local.json", "user_config.local.json", "shared_memory.local.json"}
IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "htmlcov",
}
FORBIDDEN_TRACKED_PARTS = {".ai-memory", ".ai-context", *IGNORED_DIRS}
TEXT_NAMES = {".gitignore", "LICENSE"}
TEXT_SUFFIXES = {
    ".bat",
    ".cfg",
    ".cmd",
    ".cpp",
    ".cs",
    ".h",
    ".html",
    ".js",
    ".cjs",
    ".mjs",
    ".hpp",
    ".ini",
    ".json",
    ".md",
    ".ps1",
    ".py",
    ".pyi",
    ".rst",
    ".toml",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}

FORBIDDEN_CONTENT = {
    "private project id": re.compile(r"(?i)P1{2}[01](?![0-9])"),
    "private fixture workspace": re.compile(r"(?i)ToolTes[t]"),
    "private subsystem id": re.compile(r"(?i)(?:\bLJ[C](?:Editor)?\b|A?LJ[C]Domain)"),
    "private game title": re.compile(r"(?i)Cras[h]!?\s*Crash|CrashCras[h]"),
    "private feature fixture": re.compile(
        r"(?i)SpawnRuntimeRewardDropGrou[p]|Packed[ _-]?Chun[k]|PolygonGrou[p]|L_TestLeve[l]|AutoFractur[e]"
    ),
    "private repository path": re.compile(r"(?i)[A-Za-z]:[/\\](?:GIT|UGit)[/\\]P1{2}[01]\b"),
    "private identity": re.compile(r"(?i)\b(?:mengzhoyan[g]|yaominglon[g]|tian[y]|diy[e])\b"),
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    "API token": re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    # 本项目 Hub 自己发的 token 格式。少了这条，前面几条通用模式一个都匹配不上，
    # "内容里有凭据"这类检查对我们唯一真正会签发的凭据形同不存在。
    "Memory Hub token": re.compile(r"\bmem_v\d+\.tok_[A-Za-z0-9._\-]{20,}"),
}


def _tracked_files(root: Path) -> tuple[set[Path], str | None]:
    """枚举 root 下被 Git 跟踪的文件。返回 (文件集, 错误说明)。

    两处都必须显式按 UTF-8 解码：Git 以 UTF-8 输出路径，而 `text=True` 会用本机
    locale（中文 Windows 上是 GBK）。仓库路径含非 ASCII 字符时，locale 解码会把
    toplevel 解成乱码，于是每个跟踪文件都落在 root 之外被过滤掉，
    "tracked local/runtime path" 这一整类检查静默变成零命中。

    枚举失败必须显式上报：静默返回空集会让门禁只剩内容检查，看起来仍然通过。
    """
    try:
        raw_top = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            stderr=subprocess.DEVNULL,
        )
        top = Path(raw_top.decode("utf-8").strip()).resolve()
        raw = subprocess.check_output(
            ["git", "-C", str(top), "ls-files", "-z"],
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return set(), "git executable not found"
    except subprocess.CalledProcessError:
        return set(), "not a Git working tree"
    except OSError as exc:
        return set(), f"could not run git: {exc}"
    except UnicodeDecodeError as exc:
        return set(), f"git printed a non-UTF-8 path: {exc}"

    result: set[Path] = set()
    try:
        entries = raw.decode("utf-8").split("\0")
    except UnicodeDecodeError as exc:
        return set(), f"git printed a non-UTF-8 path: {exc}"
    for value in entries:
        if not value:
            continue
        path = (top / value).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            continue
        if path.is_file():
            result.add(path)
    return result, None


def _is_local_or_runtime(root: Path, path: Path) -> bool:
    """本地凭据与运行时状态：不做内容检查（被跟踪则由 `audit` 单独判定）。"""
    if path.name in LOCAL_ONLY_NAMES:
        return True
    relative = path.relative_to(root)
    return relative.parts[0] in {"local", "memory-bank", ".ai-context"} or any(part in IGNORED_DIRS or part == ".ai-memory" for part in relative.parts)


def _source_files(root: Path, tracked: set[Path]) -> set[Path]:
    files = {path for path in tracked if not _is_local_or_runtime(root, path)}
    for path in root.rglob("*"):
        if not path.is_file() or _is_local_or_runtime(root, path):
            continue
        if path.name in TEXT_NAMES or path.suffix.lower() in TEXT_SUFFIXES:
            files.add(path)
    return files


def _read_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _audit_vendor(root: Path) -> list[str]:
    vendor = root / "vendor"
    manifest = vendor / "SHA256SUMS"
    wheels = {path.name: path for path in vendor.glob("*.whl")}
    if not manifest.is_file():
        return ["missing vendor/SHA256SUMS"]

    expected: dict[str, str] = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2:
            return ["invalid vendor/SHA256SUMS format"]
        expected[parts[1].strip()] = parts[0].lower()

    failures: list[str] = []
    if set(expected) != set(wheels):
        failures.append("vendor wheel set does not match SHA256SUMS")
    for name in sorted(set(expected).intersection(wheels)):
        digest = hashlib.sha256(wheels[name].read_bytes()).hexdigest()
        if digest != expected[name]:
            failures.append(f"vendor hash mismatch: {name}")
    return failures


def audit(root: Path | None = None, *, tracked_files: set[Path] | None = None) -> list[str]:
    root = ROOT if root is None else root.resolve()
    tracked, tracked_error = _tracked_files(root) if tracked_files is None else (tracked_files, None)
    failures: list[str] = []

    if tracked_error is not None:
        failures.append(f"cannot enumerate tracked files: {tracked_error}")

    for path in sorted(tracked):
        relative = path.relative_to(root)
        is_local_config = path.name in LOCAL_ONLY_NAMES
        in_runtime_dir = relative.parts[0] in {"local", "memory-bank", ".ai-context"} or any(part in FORBIDDEN_TRACKED_PARTS for part in relative.parts)
        if is_local_config or in_runtime_dir:
            failures.append(f"tracked local/runtime path: {relative.as_posix()}")

    for path in sorted(_source_files(root, tracked)):
        text = _read_text(path)
        if text is None:
            continue
        relative = path.relative_to(root).as_posix()
        for label, pattern in FORBIDDEN_CONTENT.items():
            if pattern.search(text):
                failures.append(f"{label}: {relative}")

    failures.extend(_audit_vendor(root))
    return sorted(set(failures))


def audit_staged() -> list[str]:
    """只审计 Git 暂存区中的模块快照，不受未暂存修改或本机凭据影响。"""
    root = ROOT.resolve()
    try:
        # Hooks may export GIT_WORK_TREE="." (and a relative index). Keep Git's
        # cwd at the checkout root so these paths retain their original meaning.
        # A worktree's .git file counts just like a standalone .git directory.
        repository = next((p for p in (root, *root.parents) if (p / ".git").exists()), root)
        def git(*args: str, input_data: bytes | None = None) -> bytes:
            return subprocess.check_output(
                ["git", "-C", str(repository), *args], input=input_data, stderr=subprocess.DEVNULL,
            )

        top = Path(git("rev-parse", "--show-toplevel").decode("utf-8").strip()).resolve()
        prefix = root.relative_to(top).as_posix()
        index_tree = git("write-tree").decode("ascii").strip()
        tree = index_tree if prefix == "." else git("rev-parse", f"{index_tree}:{prefix}").decode("ascii").strip()
        entries = []
        for entry in git("ls-tree", "-rz", "--full-tree", tree).split(b"\0"):
            if not entry:
                continue
            metadata, name = entry.split(b"\t", 1)
            mode, kind, oid = metadata.split()
            if mode not in (b"100644", b"100755") or kind != b"blob":
                return ["staged tree contains an unsafe path or link"]
            entries.append((oid, name.decode("utf-8")))
        # 直接读取索引 blob；git archive 会受 export-ignore/export-subst 影响，不能作提交审计。
        payload = git("cat-file", "--batch", input_data=b"".join(oid + b"\n" for oid, _ in entries))
        blobs = io.BytesIO(payload)
        with tempfile.TemporaryDirectory(prefix="memory-staged-audit-") as temporary:
            snapshot = Path(temporary).resolve()
            tracked: set[Path] = set()
            for oid, name in entries:
                target = (snapshot / name).resolve()
                if not target.is_relative_to(snapshot):
                    return ["staged tree contains an unsafe path or link"]
                actual_oid, kind, length = blobs.readline().split()
                size = int(length)
                if actual_oid != oid or kind != b"blob" or size < 0:
                    return ["cannot read a staged file"]
                data = blobs.read(size)
                if len(data) != size or blobs.read(1) != b"\n":
                    return ["cannot read a staged file"]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                tracked.add(target)
            if blobs.read():
                return ["unexpected staged blob data"]
            return audit(snapshot, tracked_files=tracked)
    except (OSError, ValueError, UnicodeError, subprocess.CalledProcessError):
        return ["cannot read the staged Memory tree; resolve Git conflicts and retry"]


def main(*, staged: bool = False) -> int:
    failures = audit_staged() if staged else audit()
    if failures:
        print("Public-tree audit failed:")
        for failure in failures:
            print(f"- {failure}")
        if staged:
            print("Fix the source or documentation, stage it again, then commit. The publish script does not run this check.")
        return 1
    print("Public-tree audit passed.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staged", action="store_true", help="Audit the Git index instead of working files")
    sys.exit(main(staged=parser.parse_args().staged))
