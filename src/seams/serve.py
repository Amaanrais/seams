"""`seams serve`: Relate's MCP server on a snapshot of the store, refreshed after each rescan.

Relate's MCP server keeps its database open for the whole session. So it runs on a private
copy of the store, and this proxy relays MCP messages between the agent and it. When the
store file changes (a new `seams scan`), the next request is served by a fresh Relate server
on a fresh copy: the proxy replays the agent's MCP handshake to it, so the session carries on.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, BinaryIO, TextIO

Command = Callable[[Path], list[str]]
Fingerprint = tuple[int, int, int]
RELOAD_TIMEOUT_S = 30.0


def relate_command(relate_bin: str) -> Command:
    """The command that serves one snapshot with Relate's read-only MCP server."""
    return lambda db: [relate_bin, "serve", "--mcp", "stdio", "--database", str(db), "--read-only"]


def _fingerprint(path: Path) -> Fingerprint | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _parse(line: bytes) -> Any:
    try:
        return json.loads(line)
    except ValueError:
        return None


def _key(msg_id: Any) -> str:
    return json.dumps(msg_id)


class _Child:
    """One Relate MCP server process and the snapshot it serves."""

    def __init__(self, proc: subprocess.Popen[bytes], snapshot: Path) -> None:
        self.proc = proc
        self.snapshot = snapshot
        self.retired = False


class Proxy:
    """Relays newline-delimited JSON-RPC between the agent and a Relate MCP server."""

    def __init__(self, store: Path, command: Command, out: BinaryIO,
                 log: TextIO = sys.stderr) -> None:
        self.store = Path(store)
        self.command = command
        self.out = out
        self.log = log
        self.dir = Path(tempfile.mkdtemp(prefix="seams-serve-"))
        self.lock = threading.Lock()
        self.inflight: set[str] = set()
        self.swallow: dict[str, threading.Event] = {}
        self.init_msg: dict[str, Any] | None = None
        self.initialized_msg: dict[str, Any] | None = None
        self.snapshots = 0
        self.fingerprint: Fingerprint | None = None
        self.child: _Child | None = None
        self.closing = False

    def run(self, inp: Iterable[bytes]) -> int:
        """Serve until the agent closes its side. Returns an exit code."""
        try:
            snapshot, self.fingerprint = self._snapshot()
            self.child = self._start(snapshot)
            for line in inp:
                if not line.strip():
                    continue
                msg = _parse(line)
                if isinstance(msg, dict):
                    self._note(msg)
                try:
                    self._send(self.child, line)
                except (BrokenPipeError, ValueError):
                    print("seams serve: the Relate MCP server stopped", file=self.log)
                    return 1
            return 0
        finally:
            self.close()

    def close(self) -> None:
        self.closing = True
        if self.child is not None:
            self._stop(self.child)
        shutil.rmtree(self.dir, ignore_errors=True)

    def _note(self, msg: dict[str, Any]) -> None:
        """Remember the handshake; before each request, pick up a rescanned store."""
        method = msg.get("method")
        if method == "initialize":
            self.init_msg = msg
        elif method == "notifications/initialized":
            self.initialized_msg = msg
        if method is not None and "id" in msg:
            if method != "initialize":
                self._maybe_reload()
            with self.lock:
                self.inflight.add(_key(msg["id"]))

    def _snapshot(self) -> tuple[Path, Fingerprint]:
        self.snapshots += 1
        target = self.dir / f"seams-{self.snapshots}.rl"
        with open(self.store, "rb") as src, open(target, "wb") as dst:
            st = os.fstat(src.fileno())
            shutil.copyfileobj(src, dst)
        return target, (st.st_ino, st.st_mtime_ns, st.st_size)

    def _start(self, snapshot: Path) -> _Child:
        proc = subprocess.Popen(self.command(snapshot), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE)
        child = _Child(proc, snapshot)
        threading.Thread(target=self._relay, args=(child,), daemon=True).start()
        return child

    def _relay(self, child: _Child) -> None:
        """Copy the server's messages to the agent, minus replayed handshake replies."""
        assert child.proc.stdout is not None
        for line in child.proc.stdout:
            msg = _parse(line)
            if isinstance(msg, dict) and "method" not in msg and "id" in msg:
                key = _key(msg["id"])
                with self.lock:
                    done = self.swallow.pop(key, None)
                    self.inflight.discard(key)
                if done is not None:
                    done.set()
                    continue
            with self.lock:
                try:
                    self.out.write(line)
                    self.out.flush()
                except (BrokenPipeError, ValueError):
                    return
        if not child.retired and not self.closing:
            print("seams serve: the Relate MCP server exited", file=self.log)
            with self.lock:
                try:
                    self.out.close()
                except OSError:
                    pass

    def _maybe_reload(self) -> None:
        now = _fingerprint(self.store)
        if now is None or now == self.fingerprint or self.init_msg is None:
            return
        with self.lock:
            if self.inflight:
                return
        try:
            snapshot, fingerprint = self._snapshot()
        except OSError as e:
            print(f"seams serve: could not copy the store: {e}", file=self.log)
            return
        self.fingerprint = fingerprint  # tried once per change, even if it fails below
        fresh = self._start(snapshot)
        reload_id = f"seams-reload-{self.snapshots}"
        done = threading.Event()
        with self.lock:
            self.swallow[_key(reload_id)] = done
        try:
            self._send(fresh, json.dumps(dict(self.init_msg, id=reload_id)).encode() + b"\n")
            ok = done.wait(RELOAD_TIMEOUT_S)
        except (BrokenPipeError, ValueError):
            ok = False
        if not ok:
            print("seams serve: the refreshed server did not start; still serving the "
                  "previous scan", file=self.log)
            fresh.retired = True
            self._stop(fresh)
            return
        if self.initialized_msg is not None:
            self._send(fresh, json.dumps(self.initialized_msg).encode() + b"\n")
        old, self.child = self.child, fresh
        if old is not None:
            self._stop(old)
        print("seams serve: store changed, now serving the new scan", file=self.log)

    @staticmethod
    def _send(child: _Child, line: bytes) -> None:
        assert child.proc.stdin is not None
        child.proc.stdin.write(line if line.endswith(b"\n") else line + b"\n")
        child.proc.stdin.flush()

    @staticmethod
    def _stop(child: _Child) -> None:
        child.retired = True
        try:
            if child.proc.stdin is not None:
                child.proc.stdin.close()
            child.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            child.proc.kill()
            child.proc.wait()
        child.snapshot.unlink(missing_ok=True)
