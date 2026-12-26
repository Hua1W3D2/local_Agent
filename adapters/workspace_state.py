"""Conservative source revisions; generated logs/caches are not source changes."""
import hashlib
import os
from pathlib import Path


IGNORED = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
           ".agent-logs", ".mypy_cache", ".ruff_cache", "dist", "build"}
SOURCE_SUFFIXES = {".py", ".pyi", ".ipynb", ".js", ".jsx", ".ts", ".tsx", ".c", ".h",
                   ".cpp", ".hpp", ".cc", ".rs", ".go", ".java", ".cs", ".sh", ".ps1",
                   ".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".txt", ".md",
                   ".html", ".htm", ".svg", ".css"}


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def source_revision(root: Path) -> str | None:
    """No cached mtimes: content changes with preserved timestamps still invalidate receipts."""
    digest = hashlib.sha256()
    count = 0
    total = 0
    def walk_error(error):
        raise error
    try:
        for directory, dirs, names in os.walk(root, followlinks=False, onerror=walk_error):
            dirs[:] = sorted(d for d in dirs if d not in IGNORED
                             and not (Path(directory) / d).is_symlink())
            for name in sorted(names):
                path = Path(directory) / name
                if path.suffix.lower() not in SOURCE_SUFFIXES or name.startswith(".env"):
                    continue
                if path.is_symlink():
                    return None  # Cannot certify external inputs as this workspace's source.
                count += 1
                total += path.stat().st_size
                if count > 10000 or total > 128 * 1024 * 1024:
                    return None
                digest.update(path.relative_to(root).as_posix().encode("utf-8"))
                digest.update(b"\0" + file_digest(path).encode("ascii") + b"\0")
        return digest.hexdigest()
    except OSError:
        return None


def artifact_digests(root: Path, names: list[str], *, allow_missing: bool = False) -> dict[str, str]:
    result = {}
    for name in names:
        path = (root / name).resolve()
        if not path.is_relative_to(root) or path.name.startswith(".env"):
            raise ValueError("验证产物必须是工作区内已有的普通非配置密钥文件。")
        if allow_missing and not path.exists():
            continue
        if not path.is_file():
            raise ValueError("产物必须是普通文件。")
        result[path.relative_to(root).as_posix()] = file_digest(path)
    return result
