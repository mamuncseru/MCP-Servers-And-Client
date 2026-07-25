"""Filesystem MCP server confined to a sandbox root.

Every path the model supplies goes through `Sandbox.resolve()`, which:

1. rejects NUL bytes (they truncate paths in the C layer under some syscalls),
2. joins relative paths onto the root — and refuses absolute paths that point
   outside it rather than silently letting `/` replace the root,
3. calls `Path.resolve()`, which collapses `..` **and follows symlinks**, then
4. re-checks containment *after* resolution.

Step 4 is the one that matters: checking the string before resolution catches `..`
but not a symlink inside the sandbox pointing at `/etc`. Checking after resolution
catches both, which is why the containment test lives there and nowhere else.

`fs://sandbox` is the only resource: MCP resource templates match a single path
segment, so a `fs://file/{path}` template cannot address `sub/dir/file.txt`. Reads
therefore go through the `read_file` tool, which has no such restriction.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

DEFAULT_MAX_READ_BYTES = 256 * 1024
DEFAULT_MAX_ENTRIES = 200
DEFAULT_MAX_RESULTS = 100


class SandboxError(ValueError):
    """A path fell outside the sandbox, or was malformed."""


@dataclass(frozen=True)
class Sandbox:
    """A resolved root directory that all paths must stay inside."""

    root: Path

    @classmethod
    def create(cls, root: str | Path) -> "Sandbox":
        resolved = Path(root).expanduser().resolve()
        if not resolved.is_dir():
            raise SandboxError(f"sandbox root is not a directory: {resolved}")
        return cls(resolved)

    def resolve(self, path: str | None, *, must_exist: bool = False) -> Path:
        """Resolve `path` inside the sandbox or raise `SandboxError`."""
        raw = (path or ".").strip()
        if "\x00" in raw:
            raise SandboxError("path contains a NUL byte")

        candidate = Path(raw)
        if candidate.is_absolute():
            # Don't let an absolute path silently replace the root during join;
            # accept it only if it already points inside the sandbox.
            target = candidate
        else:
            target = self.root / candidate

        resolved = target.expanduser().resolve()

        # Containment is checked *after* symlink resolution — this is what stops
        # a symlink inside the sandbox from pointing at /etc/passwd.
        if resolved != self.root and self.root not in resolved.parents:
            raise SandboxError(
                f"path escapes the sandbox: {raw!r} resolves to {resolved}, "
                f"which is outside {self.root}"
            )

        if must_exist and not resolved.exists():
            raise SandboxError(f"no such file or directory: {self.relative(resolved)}")

        return resolved

    def relative(self, path: Path) -> str:
        """Render `path` relative to the root (never leaks the absolute prefix)."""
        try:
            rel = path.resolve().relative_to(self.root)
        except ValueError:  # pragma: no cover - only reachable on misuse
            return str(path)
        return str(rel) if str(rel) != "." else "."


def _looks_binary(chunk: bytes) -> bool:
    if b"\x00" in chunk:
        return True
    # Heuristic: a high share of non-text bytes.
    text_bytes = bytes(range(0x20, 0x7F)) + b"\n\r\t\f\b"
    nontext = sum(1 for byte in chunk if byte not in text_bytes)
    return bool(chunk) and nontext / len(chunk) > 0.30


def _entry_info(sandbox: Sandbox, path: Path) -> dict[str, Any]:
    stat = path.lstat()
    try:
        # Use the literal location, not the resolved one — for a symlink the
        # resolved path would name the target and read as if it were the entry.
        rel = str(path.relative_to(sandbox.root))
    except ValueError:
        rel = sandbox.relative(path)
    return {
        "path": rel,
        "name": path.name,
        "type": "directory" if path.is_dir() else "file",
        "size_bytes": stat.st_size,
        "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime)),
        "symlink": path.is_symlink(),
    }


def build_server(
    root: str | Path,
    *,
    read_only: bool = False,
    max_read_bytes: int = DEFAULT_MAX_READ_BYTES,
    name: str = "filesystem",
) -> FastMCP:
    """Build the filesystem MCP server rooted at `root`.

    Args:
        root: Directory the server is confined to.
        read_only: Do not register `write_file`.
        max_read_bytes: Cap on a single `read_file` response.
    """
    sandbox = Sandbox.create(root)

    server = FastMCP(
        name,
        log_level="WARNING",
        instructions=(
            f"Filesystem access confined to {sandbox.root.name}/. Paths are relative "
            "to the sandbox root; anything resolving outside it is rejected. "
            + ("This server is read-only." if read_only else "")
        ),
    )

    # -------------------------------------------------------------- resources

    @server.resource(
        "fs://sandbox",
        name="sandbox root",
        description="Sandbox root, mode, and a listing of its top level.",
        mime_type="application/json",
    )
    def sandbox_info() -> str:
        entries = sorted(sandbox.root.iterdir(), key=lambda p: (p.is_file(), p.name))
        return json.dumps(
            {
                "root": str(sandbox.root),
                "read_only": read_only,
                "max_read_bytes": max_read_bytes,
                "entries": [_entry_info(sandbox, p) for p in entries[:DEFAULT_MAX_ENTRIES]],
            },
            indent=2,
        )

    # ------------------------------------------------------------------ tools

    @server.tool()
    def read_file(path: str, max_bytes: int | None = None) -> dict[str, Any]:
        """Read a UTF-8 text file from inside the sandbox.

        Args:
            path: Path relative to the sandbox root.
            max_bytes: Override the read cap for this call.
        """
        target = sandbox.resolve(path, must_exist=True)
        if target.is_dir():
            raise SandboxError(
                f"{sandbox.relative(target)} is a directory; use list_directory"
            )

        cap = min(int(max_bytes), max_read_bytes) if max_bytes else max_read_bytes
        data = target.read_bytes()
        truncated = len(data) > cap
        chunk = data[:cap]

        if _looks_binary(chunk[:4096]):
            raise SandboxError(
                f"{sandbox.relative(target)} looks binary "
                f"({len(data)} bytes); use file_info instead"
            )

        return {
            "path": sandbox.relative(target),
            "content": chunk.decode("utf-8", errors="replace"),
            "bytes": len(chunk),
            "total_bytes": len(data),
            "truncated": truncated,
        }

    @server.tool()
    def list_directory(
        path: str = ".", recursive: bool = False, max_entries: int = DEFAULT_MAX_ENTRIES
    ) -> dict[str, Any]:
        """List a directory inside the sandbox.

        Args:
            path: Directory relative to the sandbox root.
            recursive: Walk subdirectories too.
            max_entries: Cap on returned entries.
        """
        target = sandbox.resolve(path, must_exist=True)
        if not target.is_dir():
            raise SandboxError(f"{sandbox.relative(target)} is not a directory")

        cap = max(1, min(int(max_entries), 1000))
        iterator = target.rglob("*") if recursive else target.iterdir()
        entries: list[dict[str, Any]] = []
        truncated = False
        for child in sorted(iterator, key=lambda p: str(p)):
            try:
                # Skip anything that resolves outside (a symlink to /etc, say).
                sandbox.resolve(str(child))
            except SandboxError:
                continue
            if len(entries) >= cap:
                truncated = True
                break
            entries.append(_entry_info(sandbox, child))

        return {
            "path": sandbox.relative(target),
            "count": len(entries),
            "truncated": truncated,
            "entries": entries,
        }

    @server.tool()
    def search_files(
        pattern: str,
        path: str = ".",
        contains: str | None = None,
        max_results: int = DEFAULT_MAX_RESULTS,
    ) -> dict[str, Any]:
        """Find files by glob, optionally filtering to those containing a string.

        Args:
            pattern: Glob such as '*.py' or 'docs/*.md'.
            path: Directory to search under, relative to the sandbox root.
            contains: Only return files whose text contains this substring.
            max_results: Cap on returned matches.
        """
        base = sandbox.resolve(path, must_exist=True)
        if not base.is_dir():
            raise SandboxError(f"{sandbox.relative(base)} is not a directory")

        cap = max(1, min(int(max_results), 500))
        matches: list[dict[str, Any]] = []
        for candidate in sorted(base.rglob("*")):
            if len(matches) >= cap:
                break
            if not candidate.is_file():
                continue
            try:
                resolved = sandbox.resolve(str(candidate))
            except SandboxError:
                continue
            rel = sandbox.relative(resolved)
            if not (
                fnmatch.fnmatch(candidate.name, pattern)
                or fnmatch.fnmatch(rel, pattern)
            ):
                continue
            entry = {"path": rel, "size_bytes": resolved.stat().st_size}
            if contains is not None:
                try:
                    text = resolved.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if contains not in text:
                    continue
                line_no = next(
                    (
                        i
                        for i, line in enumerate(text.splitlines(), start=1)
                        if contains in line
                    ),
                    None,
                )
                entry["first_match_line"] = line_no
            matches.append(entry)

        return {
            "pattern": pattern,
            "contains": contains,
            "count": len(matches),
            "matches": matches,
        }

    @server.tool()
    def file_info(path: str) -> dict[str, Any]:
        """Report size, type and modification time for one path.

        Args:
            path: Path relative to the sandbox root.
        """
        target = sandbox.resolve(path, must_exist=True)
        info = _entry_info(sandbox, target)
        if target.is_file():
            with target.open("rb") as handle:
                info["binary"] = _looks_binary(handle.read(4096))
        return info

    if not read_only:

        @server.tool()
        def write_file(
            path: str, content: str, create_parents: bool = False
        ) -> dict[str, Any]:
            """Write UTF-8 text to a file inside the sandbox (overwrites).

            Args:
                path: Destination relative to the sandbox root.
                content: Text to write.
                create_parents: Create missing parent directories.
            """
            target = sandbox.resolve(path)
            if target == sandbox.root:
                raise SandboxError("refusing to write over the sandbox root")
            if target.is_dir():
                raise SandboxError(
                    f"{sandbox.relative(target)} is a directory, not a file"
                )

            parent = target.parent
            # The parent is re-resolved so a symlinked parent cannot redirect the
            # write outside the sandbox between checks.
            sandbox.resolve(str(parent))
            if not parent.exists():
                if not create_parents:
                    raise SandboxError(
                        f"parent directory does not exist: "
                        f"{sandbox.relative(parent)} (pass create_parents=true)"
                    )
                parent.mkdir(parents=True, exist_ok=True)

            data = content.encode("utf-8")
            target.write_bytes(data)
            return {
                "path": sandbox.relative(target),
                "bytes_written": len(data),
                "created": True,
            }

    server.sandbox = sandbox  # type: ignore[attr-defined]
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Sandboxed filesystem MCP server")
    parser.add_argument(
        "--root",
        default=os.environ.get("MCP_FS_ROOT", "."),
        help="Sandbox root directory (defaults to $MCP_FS_ROOT or cwd)",
    )
    parser.add_argument("--read-only", action="store_true")
    parser.add_argument("--max-read-bytes", type=int, default=DEFAULT_MAX_READ_BYTES)
    parser.add_argument("--name", default="filesystem")
    args = parser.parse_args(argv)

    server = build_server(
        args.root,
        read_only=args.read_only,
        max_read_bytes=args.max_read_bytes,
        name=args.name,
    )
    server.run("stdio")


if __name__ == "__main__":
    main()
