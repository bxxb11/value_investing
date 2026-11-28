"""Stdio JSON-RPC client for pulling read-only Robinhood snapshots through the proxy."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from investment_agent.mcp.readonly_proxy import is_tool_allowed_readonly, resolve_upstream_command


class RobinhoodAuthRequiredError(RuntimeError):
    """Raised when the upstream Robinhood session needs interactive browser/Push login."""


class RobinhoodMcpSyncClient:
    """Synchronous JSON-RPC 2.0 MCP client that fetches accounts, positions, cash, and orders."""

    def __init__(
        self,
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.cmd = list(cmd)
        self.env = env
        self.timeout_seconds = timeout_seconds
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 1

    @classmethod
    def for_backend(
        cls,
        *,
        backend: str = "robinhood-for-agents",
        mode: str = "standard",
        custom_cmd: list[str] | None = None,
        use_readonly_proxy: bool = True,
    ) -> RobinhoodMcpSyncClient:
        """Build a sync client, wrapped through our ReadOnlyMcpProxy CLI by default."""
        if use_readonly_proxy:
            cmd = [
                sys.executable,
                "-m",
                "investment_agent",
                "robinhood-readonly-mcp",
                "--backend",
                backend,
                "--mode",
                mode,
            ]
            if backend == "custom" and custom_cmd:
                cmd.extend(["--upstream-cmd", *custom_cmd])
            return cls(cmd)
        return cls(resolve_upstream_command(backend=backend, mode=mode, custom_cmd=custom_cmd))

    def __enter__(self) -> RobinhoodMcpSyncClient:
        merged_env = os.environ.copy()
        if self.env:
            merged_env.update(self.env)
        self._proc = subprocess.Popen(
            self.cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            env=merged_env,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._initialize()
        return self

    def __exit__(self, *args: object) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
        except OSError:
            pass
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

    def _send(self, payload: dict[str, Any]) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
        self._proc.stdin.flush()

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        assert self._proc is not None and self._proc.stdout is not None
        req_id = self._next_id
        self._next_id += 1
        req: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            req["params"] = params
        self._send(req)

        while True:
            raw_line = self._proc.stdout.readline()
            if not raw_line:
                raise RuntimeError(f"MCP server closed stream before responding to {method}")
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("id") == req_id:
                if "error" in msg and msg["error"] is not None:
                    raise RuntimeError(f"MCP error on {method}: {msg['error']}")
                return msg.get("result")

    def _initialize(self) -> None:
        self._rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "personal-investment-agent", "version": "0.1.0"},
            },
        )
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def list_tools(self) -> list[dict[str, Any]]:
        result = self._rpc("tools/list") or {}
        tools = result.get("tools") or []
        return [
            t
            for t in tools
            if isinstance(t, dict)
            and is_tool_allowed_readonly(
                str(t.get("name") or ""),
                t.get("annotations") if isinstance(t.get("annotations"), dict) else None,
            )
        ]

    def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> Any:
        if not is_tool_allowed_readonly(tool_name):
            raise PermissionError(f"Refusing non-readonly MCP tool call: {tool_name}")
        result = self._rpc(
            "tools/call",
            {"name": tool_name, "arguments": arguments or {}},
        )
        return _extract_tool_payload(result)

    def fetch_portfolio_bundle(self) -> dict[str, Any]:
        """Auto-discover available read-only tools and pull accounts, positions, cash & orders."""
        tools = self.list_tools()
        tool_names = [str(t["name"]) for t in tools]

        bundle: dict[str, Any] = {
            "accounts": [],
            "positions": [],
            "cash_balances": [],
            "orders": [],
            "dividends": [],
            "discovered_tools": tool_names,
        }

        acct_tool = _pick_best_tool(
            tool_names,
            preferred=(
                "robinhood_get_accounts",
                "get_accounts",
                "list_accounts",
                "get_account_profile",
                "account_summary",
            ),
            keywords=("account",),
            exclude=("bank", "crypto", "transfer", "margin_call", "onboarding"),
        )
        if acct_tool:
            raw_accts = self.call_tool(acct_tool)
            bundle["accounts"] = _coerce_records(raw_accts, ("accounts", "results", "data"))

        pos_tool = _pick_best_tool(
            tool_names,
            preferred=(
                "robinhood_get_positions",
                "robinhood_get_stock_positions",
                "robinhood_get_equity_positions",
                "get_positions",
                "list_positions",
                "get_stock_positions",
                "get_portfolio_holdings",
                "get_holdings",
            ),
            keywords=("position", "holding"),
            exclude=("option", "crypto", "close"),
        )
        if pos_tool:
            raw_pos = self.call_tool(pos_tool)
            if (
                isinstance(raw_pos, dict)
                and all(isinstance(v, dict) for v in raw_pos.values())
                and "positions" not in raw_pos
                and "holdings" not in raw_pos
            ):
                bundle["positions"] = raw_pos
            else:
                bundle["positions"] = _coerce_records(
                    raw_pos, ("positions", "holdings", "results", "data")
                )

        port_tool = _pick_best_tool(
            tool_names,
            preferred=(
                "robinhood_get_portfolio",
                "robinhood_get_portfolio_summary",
                "robinhood_get_balances",
                "get_portfolio",
                "get_portfolio_summary",
                "get_balances",
                "get_account_balances",
            ),
            keywords=("portfolio", "balance", "cash"),
            exclude=("historical", "history", "chart"),
        )
        if port_tool and port_tool != pos_tool:
            raw_port = self.call_tool(port_tool)
            if isinstance(raw_port, dict):
                bundle["portfolio"] = raw_port
                if not bundle["cash_balances"] and isinstance(raw_port.get("cash_balances"), list):
                    bundle["cash_balances"] = raw_port["cash_balances"]
            elif isinstance(raw_port, list):
                bundle["cash_balances"] = raw_port

        orders_tool = _pick_best_tool(
            tool_names,
            preferred=(
                "robinhood_get_equity_orders",
                "robinhood_get_orders",
                "robinhood_get_stock_orders",
                "get_orders",
                "list_orders",
                "get_order_history",
                "get_stock_orders",
            ),
            keywords=("order",),
            exclude=("option", "crypto", "advanced", "place", "cancel", "replace"),
        )
        if orders_tool:
            raw_orders = self.call_tool(orders_tool)
            bundle["orders"] = _coerce_records(raw_orders, ("orders", "results", "data"))

        div_tool = _pick_best_tool(
            tool_names,
            preferred=("get_dividends", "list_dividends"),
            keywords=("dividend",),
            exclude=(),
        )
        if div_tool:
            raw_divs = self.call_tool(div_tool)
            bundle["dividends"] = _coerce_records(raw_divs, ("dividends", "results", "data"))

        return bundle


def _pick_best_tool(
    tool_names: list[str],
    *,
    preferred: tuple[str, ...],
    keywords: tuple[str, ...],
    exclude: tuple[str, ...],
) -> str | None:
    lower_map = {name.lower(): name for name in tool_names}
    for cand in preferred:
        if cand in lower_map:
            return lower_map[cand]
    for name in tool_names:
        low = name.lower()
        if any(ex in low for ex in exclude):
            continue
        if any(kw in low for kw in keywords):
            return name
    return None


def _coerce_records(raw: Any, nested_keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict):
        for key in nested_keys:
            inner = raw.get(key)
            if isinstance(inner, list):
                return [item for item in inner if isinstance(item, dict)]
        return [raw]
    return []


def _extract_tool_payload(result: Any) -> Any:
    if not isinstance(result, dict):
        return result

    is_error = bool(result.get("isError"))
    if "structuredContent" in result and result["structuredContent"] is not None:
        return result["structuredContent"]

    content = result.get("content")
    texts: list[str] = []
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(str(block.get("text") or ""))

    combined = "\n".join(texts).strip()
    lowered = combined.lower()
    if is_error or "not_authenticated" in lowered or "tokenexpirederror" in lowered:
        if any(
            token in lowered
            for token in (
                "not_authenticated",
                "unauthorized",
                "tokenexpired",
                "login",
                "authenticate",
            )
        ):
            raise RobinhoodAuthRequiredError(
                "Robinhood session is not authenticated. Open Antigravity and invoke the "
                "read-only Robinhood browser login flow first (no passwords stored): "
                f"{combined}"
            )
        if is_error:
            raise RuntimeError(f"Robinhood MCP tool returned error: {combined}")

    if not combined:
        return result

    try:
        return json.loads(combined)
    except json.JSONDecodeError:
        # Handle JSON nested after prefix line if any
        for idx, ch in enumerate(combined):
            if ch in "{[":
                try:
                    return json.loads(combined[idx:])
                except json.JSONDecodeError:
                    break
        return {"raw_text": combined}


def load_payload_file(path: Path | str) -> dict[str, Any]:
    """Load a captured Robinhood JSON payload from disk."""
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in Robinhood payload file: {path}")
    return raw
