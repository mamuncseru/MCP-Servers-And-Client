# 02 · Sandboxed filesystem & escapes

The filesystem server (`mcpsuite/servers/fs_server.py`) confines every read,
write, directory listing, and search to a single root directory using
`Sandbox.resolve()`.

## 1. Why containment must happen *after* symlink resolution

A naive sandbox checks for `".."` in the string or joins `root / candidate`.
Both fail in real environments:

- In Python's `pathlib`, `Path("/sandbox") / "/etc/passwd"` evaluates to
  `Path("/etc/passwd")`, discarding the sandbox root.
- A symlink inside the sandbox (`workspace/escape_link -> /tmp/secret.txt`)
  contains no `".."` at all, yet reading it escapes the root.

`Sandbox.resolve()` rejects NUL bytes, checks absolute paths explicitly, calls
`Path.resolve()` (which collapses `..` and follows symlinks), and **then**
verifies that `resolved == self.root` or `self.root in resolved.parents`.

## 2. Test escape attempts directly

```python
import tempfile
from pathlib import Path
from mcpsuite.servers.fs_server import Sandbox, SandboxError

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "workspace"
    root.mkdir()
    (root / "notes.txt").write_text("hello from inside the sandbox\n")

    outside = Path(tmp) / "secret.txt"
    outside.write_text("do not leak\n")
    (root / "escape_link").symlink_to(outside)

    sb = Sandbox.create(root)
    for attempt in ["notes.txt", "../../etc/passwd", "/etc/passwd", "escape_link"]:
        try:
            resolved = sb.resolve(attempt)
            print("ALLOW:", attempt, "->", sb.relative(resolved))
        except SandboxError as exc:
            print("BLOCK:", attempt, "->", exc)
```

Real output (temporary directory path abbreviated as `<tmp>`):

```text
ALLOW: notes.txt -> notes.txt
BLOCK: ../../etc/passwd -> path escapes the sandbox: '../../etc/passwd' resolves to /tmp/etc/passwd, which is outside <tmp>/workspace
BLOCK: /etc/passwd -> path escapes the sandbox: '/etc/passwd' resolves to /etc/passwd, which is outside <tmp>/workspace
BLOCK: escape_link -> path escapes the sandbox: 'escape_link' resolves to <tmp>/secret.txt, which is outside <tmp>/workspace
```

## 3. Additional safeguards in the filesystem server

- **Directory listings and search**: `list_directory` and `search_files` call
  `sandbox.resolve()` on every child entry and silently skip any symlink that
  points outside the sandbox.
- **Parent re-resolution on write**: `write_file` re-resolves `target.parent`
  so a symlinked parent directory cannot redirect a write outside the root.
- **Binary guard and read caps**: `read_file` rejects binary files (NUL byte or
  > 30% non-text bytes in the first 4096 bytes) and caps reads at
  `--max-read-bytes` (default 256 KiB).
- **Read-only mode**: passing `--read-only` omits `write_file` from server
  registration completely.

## 4. Why file reads use a tool instead of a resource template

MCP resource templates match a single path segment, so `fs://file/{path}` cannot
address nested paths like `reports/pending-orders.md`. The filesystem server
therefore exposes `fs://sandbox` as its only resource and handles file reads
through the `read_file` tool.

## 5. Running standalone over stdio

```bash
.venv/bin/python -m mcpsuite.servers.fs_server --root ./workspace --read-only
```
