"""Read-only MCP stdio proxy enforcing RECOMMEND_ONLY (PRD §7.2)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

# Any tool whose name contains one of these tokens (or starts with close_) is strictly blocked.
WRITE_DENY_TOKENS: frozenset[str] = frozenset(
    {
        "place",
        "cancel",
        "submit",
        "execute",
        "buy",
        "sell",
        "trade",
        "short",
        "cover",
        "exercise",
        "liquidate",
        "transfer",
        "deposit",
        "withdraw",
        "ach",
        "wire",
        "add",
        "create",
        "delete",
        "remove",
        "update",
        "modify",
        "edit",
        "replace",
        "set",
        "approve",
        "send",
        "post",
        "patch",
        "put",
        "borrow",
        "repay",
        "enable",
        "disable",
        "open",
        "follow",
        "unfollow",
        "subscribe",
        "unsubscribe",
        "dismiss",
        "acknowledge",
        "archive",
        "rename",
        "move",
        "link",
        "unlink",
        "register",
        "mark",
    }
)

AUTH_ALLOW_TOKENS: frozenset[str] = frozenset(
    {
        "login",
        "logout",
        "auth",
        "session",
        "whoami",
        "status",
    }
)

READ_ALLOW_TOKENS: frozenset[str] = frozenset(
    {
        "get",
        "list",
        "fetch",
        "read",
        "show",
        "view",
        "search",
        "lookup",
        "find",
        "describe",
        "inspect",
        "check",
        "quote",
        "quotes",
        "price",
        "prices",
        "portfolio",
        "position",
        "positions",
        "holding",
        "holdings",
        "account",
        "accounts",
        "balance",
        "balances",
        "cash",
        "history",
        "orders",
        "order",
        "dividend",
        "dividends",
        "earnings",
        "news",
        "fundamental",
        "fundamentals",
        "watchlist",
        "watchlists",
        "market",
        "markets",
        "historical",
        "historicals",
        "option",
        "options",
        "chain",
        "crypto",
        "instrument",
        "instruments",
        "profile",
        "summary",
        "performance",
    }
)


def _tokenize_tool_name(tool_name: str) -> list[str]:
    """Split snake_case, kebab-case, camelCase, dot, and slash names into lowercase tokens."""
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", tool_name.strip())
    return [tok.lower() for tok in re.split(r"[^a-zA-Z0-9]+", expanded) if tok]


def is_tool_allowed_readonly(
    tool_name: str,
    annotations: dict[str, Any] | None = None,
) -> bool:
    """Return True if tool is strictly read-only or interactive OAuth session login."""
    if not tool_name or not tool_name.strip():
        return False

    if annotations:
        if annotations.get("readOnlyHint") is False:
            return False
        if annotations.get("destructiveHint") is True:
            return False

    normalized = tool_name.strip().lower()
    if (
        normalized.startswith("close_")
        or "close_position" in normalized
        or "close_order" in normalized
    ):
        return False

    tokens = _tokenize_tool_name(tool_name)
    if not tokens:
        return False

    if any(tok in WRITE_DENY_TOKENS for tok in tokens):
        return False

    # Allow interactive OAuth/browser session tools (unless they write orders/credentials)
    if any(tok in AUTH_ALLOW_TOKENS for tok in tokens) or "browser_login" in normalized:
        return True

    # Deny order-management ambiguity unless explicitly reading history/status or listing orders
    if tokens == ["order"]:
        return False

    return any(tok in READ_ALLOW_TOKENS for tok in tokens)


def _find_bun_x_prefix() -> list[str]:
    bun_exe = shutil.which("bun")
    if not bun_exe:
        candidate = Path.home() / ".bun" / "bin" / ("bun.exe" if os.name == "nt" else "bun")
        if candidate.exists():
            bun_exe = str(candidate)
    if bun_exe:
        return [bun_exe, "x"]

    bunx_exe = shutil.which("bunx")
    if not bunx_exe:
        candidate_x = Path.home() / ".bun" / "bin" / ("bunx.exe" if os.name == "nt" else "bunx")
        if candidate_x.exists():
            bunx_exe = str(candidate_x)
    return [bunx_exe or "bunx"]


def _find_uvx() -> str:
    found = shutil.which("uvx")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / ("uvx.exe" if os.name == "nt" else "uvx")
    if candidate.exists():
        return str(candidate)
    return "uvx"


def resolve_upstream_command(
    backend: str,
    mode: str = "standard",
    custom_cmd: list[str] | None = None,
) -> list[str]:
    """Resolve the stdio command for the selected Robinhood MCP backend."""
    if backend == "robinhood-for-agents":
        prefix = _find_bun_x_prefix()
        if mode == "web":
            return [*prefix, "robinhood-for-agents", "--mode", "web"]
        return [*prefix, "robinhood-for-agents"]

    if backend == "robinhood-mcp":
        return [_find_uvx(), "robinhood-mcp"]

    if backend == "custom":
        if not custom_cmd:
            raise ValueError("--upstream-cmd is required when --backend=custom")
        return list(custom_cmd)

    raise ValueError(f"Unsupported Robinhood MCP backend: {backend!r}")


class ReadOnlyMcpProxy:
    """JSON-RPC 2.0 MCP proxy that filters tools/list and blocks write tools/call requests."""

    def __init__(self, *, log_stderr: bool = True) -> None:
        self._lock = threading.Lock()
        self._tools_list_request_ids: set[str] = set()
        self._log_stderr = log_stderr
        self.blocked_tool_names: list[str] = []

    def filter_client_request(
        self,
        msg: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Inspect an incoming client JSON-RPC message before forwarding upstream.

        Returns ``(forward_msg, immediate_error_response)``.
        """
        method = msg.get("method")
        msg_id = msg.get("id")

        if method == "tools/list" and msg_id is not None:
            with self._lock:
                self._tools_list_request_ids.add(json.dumps(msg_id, sort_keys=True))

        if method == "tools/call":
            params = msg.get("params") or {}
            tool_name = str(params.get("name") or "")
            if not is_tool_allowed_readonly(tool_name):
                error_response = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {
                        "code": -32003,
                        "message": (
                            "Blocked by Personal Investment Agent READ-ONLY policy (PRD §7.2): "
                            f"tool '{tool_name}' is not permitted in RECOMMEND_ONLY mode."
                        ),
                    },
                }
                if self._log_stderr:
                    print(
                        f"[robinhood-readonly-mcp] Blocked write/disallowed tool call: {tool_name}",
                        file=sys.stderr,
                        flush=True,
                    )
                return None, error_response

        return msg, None

    def filter_upstream_response(self, msg: dict[str, Any]) -> dict[str, Any]:
        """Inspect an upstream JSON-RPC response and strip non-readonly tools from tools/list."""
        msg_id = msg.get("id")
        if msg_id is None:
            return msg

        id_key = json.dumps(msg_id, sort_keys=True)
        with self._lock:
            is_tools_list = id_key in self._tools_list_request_ids
            if is_tools_list:
                self._tools_list_request_ids.discard(id_key)

        if not is_tools_list:
            return msg

        result = msg.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            return msg

        allowed: list[dict[str, Any]] = []
        blocked: list[str] = []
        for tool in result["tools"]:
            if not isinstance(tool, dict):
                continue
            name = str(tool.get("name") or "")
            annotations = (
                tool.get("annotations") if isinstance(tool.get("annotations"), dict) else None
            )
            if is_tool_allowed_readonly(name, annotations):
                allowed.append(tool)
            else:
                blocked.append(name)

        self.blocked_tool_names = blocked
        if self._log_stderr:
            print(
                f"[robinhood-readonly-mcp] Exposed {len(allowed)} read-only tools "
                f"(blocked {len(blocked)} write/disallowed tools).",
                file=sys.stderr,
                flush=True,
            )

        filtered_msg = dict(msg)
        filtered_result = dict(result)
        filtered_result["tools"] = allowed
        filtered_msg["result"] = filtered_result
        return filtered_msg

    def run_stdio(
        self,
        upstream_cmd: list[str],
        env: dict[str, str] | None = None,
    ) -> int:
        """Spawn the upstream MCP server and relay filtered JSON-RPC lines over stdio."""
        merged_env = os.environ.copy()
        if env:
            merged_env.update(env)

        proc = subprocess.Popen(
            upstream_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            env=merged_env,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        assert proc.stdin is not None
        assert proc.stdout is not None

        stdout_lock = threading.Lock()

        def _write_client(payload: dict[str, Any]) -> None:
            line = json.dumps(payload, separators=(",", ":"))
            with stdout_lock:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()

        def _pump_client_to_upstream() -> None:
            try:
                for raw_line in sys.stdin:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    forward_msg, err_resp = self.filter_client_request(msg)
                    if err_resp is not None:
                        if msg.get("id") is not None:
                            _write_client(err_resp)
                        continue
                    if forward_msg is not None:
                        proc.stdin.write(json.dumps(forward_msg, separators=(",", ":")) + "\n")
                        proc.stdin.flush()
            except BrokenPipeError:
                pass
            finally:
                with contextlib.suppress(OSError):
                    proc.stdin.close()

        def _pump_upstream_to_client() -> None:
            try:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    out_msg = self.filter_upstream_response(msg)
                    _write_client(out_msg)
            except BrokenPipeError:
                pass

        client_thread = threading.Thread(target=_pump_client_to_upstream, daemon=True)
        upstream_thread = threading.Thread(target=_pump_upstream_to_client, daemon=True)
        client_thread.start()
        upstream_thread.start()

        try:
            upstream_thread.join()
            client_thread.join(timeout=1.0)
            return proc.wait(timeout=5.0)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
