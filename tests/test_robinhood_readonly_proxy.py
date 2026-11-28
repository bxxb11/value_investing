"""Tests for the read-only Robinhood MCP proxy and upstream command resolution."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from investment_agent.ingestion.robinhood_mcp_client import RobinhoodMcpSyncClient
from investment_agent.mcp.readonly_proxy import (
    ReadOnlyMcpProxy,
    is_tool_allowed_readonly,
    resolve_upstream_command,
)


@pytest.mark.parametrize(
    "tool_name",
    [
        "get_accounts",
        "list_positions",
        "get_portfolio_summary",
        "get_order_history",
        "get_dividends",
        "search_instruments",
        "robinhood_browser_login",
        "check_auth_status",
        "getAccountBalances",
        "fetchStockPositions",
    ],
)
def test_readonly_tool_allowlist(tool_name: str) -> None:
    assert is_tool_allowed_readonly(tool_name) is True


@pytest.mark.parametrize(
    "tool_name",
    [
        "place_order",
        "place_buy_order",
        "place_sell_order",
        "cancel_order",
        "cancelAllOrders",
        "submit_option_order",
        "execute_trade",
        "buy_stock",
        "sell_crypto",
        "transfer_funds",
        "ach_deposit",
        "withdraw_cash",
        "close_position",
        "close_all_positions",
        "create_watchlist",
        "delete_watchlist",
        "update_account",
        "set_margin",
        "robinhood_add_to_watchlist",
        "robinhood_follow_watchlist",
        "order",
        "unknown_mystery_tool",
    ],
)
def test_readonly_tool_denylist(tool_name: str) -> None:
    assert is_tool_allowed_readonly(tool_name) is False


def test_readonly_respects_mcp_annotations() -> None:
    assert is_tool_allowed_readonly("get_portfolio", {"readOnlyHint": False}) is False
    assert is_tool_allowed_readonly("get_portfolio", {"destructiveHint": True}) is False
    assert is_tool_allowed_readonly("get_portfolio", {"readOnlyHint": True}) is True


def test_resolve_upstream_command() -> None:
    std_cmd = resolve_upstream_command("robinhood-for-agents", "standard")
    assert std_cmd[-1] == "robinhood-for-agents"
    web_cmd = resolve_upstream_command("robinhood-for-agents", "web")
    assert web_cmd[-3:] == ["robinhood-for-agents", "--mode", "web"]
    py_cmd = resolve_upstream_command("robinhood-mcp")
    assert py_cmd[-1] == "robinhood-mcp"
    custom = resolve_upstream_command("custom", custom_cmd=["python", "server.py"])
    assert custom == ["python", "server.py"]


def test_proxy_filters_tools_list_and_blocks_calls() -> None:
    proxy = ReadOnlyMcpProxy(log_stderr=False)

    req_list, err = proxy.filter_client_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert err is None
    assert req_list is not None

    filtered = proxy.filter_upstream_response(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "tools": [
                    {"name": "get_accounts", "description": "Read accounts"},
                    {"name": "get_positions", "description": "Read positions"},
                    {"name": "place_order", "description": "Place trade order"},
                    {"name": "cancel_order", "description": "Cancel order"},
                ]
            },
        }
    )
    exposed_names = [t["name"] for t in filtered["result"]["tools"]]
    assert exposed_names == ["get_accounts", "get_positions"]
    assert proxy.blocked_tool_names == ["place_order", "cancel_order"]

    fwd, block_err = proxy.filter_client_request(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "place_order", "arguments": {"symbol": "MSFT", "qty": 10}},
        }
    )
    assert fwd is None
    assert block_err is not None
    assert block_err["error"]["code"] == -32003
    assert "RECOMMEND_ONLY" in block_err["error"]["message"]


def test_readonly_proxy_end_to_end_over_stdio(tmp_path: Path) -> None:
    mock_server = tmp_path / "mock_mcp.py"
    mock_server.write_text(
        """
import json, sys

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {"protocolVersion": "2024-11-05", "capabilities": {}},
        }
    elif method == "tools/list":
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "tools": [
                    {"name": "get_accounts"},
                    {"name": "get_positions"},
                    {"name": "get_portfolio"},
                    {"name": "get_orders"},
                    {"name": "place_order"},
                    {"name": "transfer_funds"}
                ]
            },
        }
    elif method == "tools/call":
        name = msg["params"]["name"]
        if name == "get_accounts":
            data = [
                {
                    "account_number": "RH-101",
                    "brokerage_account_type": "taxable",
                    "cash": "5500.00",
                }
            ]
        elif name == "get_positions":
            data = [
                {
                    "symbol": "VOO",
                    "quantity": "100",
                    "average_buy_price": "450",
                    "price": "530",
                    "asset_type": "etf",
                }
            ]
        elif name == "get_portfolio":
            data = {"equity": "58500.00"}
        elif name == "get_orders":
            data = []
        else:
            resp = {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32601, "message": "unexpected tool"},
            }
            print(json.dumps(resp), flush=True)
            continue
        resp = {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {"content": [{"type": "text", "text": json.dumps(data)}]},
        }
    else:
        continue
    print(json.dumps(resp), flush=True)
""",
        encoding="utf-8",
    )

    with RobinhoodMcpSyncClient.for_backend(
        backend="custom",
        custom_cmd=[sys.executable, str(mock_server)],
        use_readonly_proxy=True,
    ) as client:
        tools = [t["name"] for t in client.list_tools()]
        assert "place_order" not in tools
        assert "transfer_funds" not in tools
        assert "get_positions" in tools

        # Even bypassing client.list_tools(), _rpc tools/call must be blocked by the proxy
        with pytest.raises(RuntimeError, match="RECOMMEND_ONLY"):
            client._rpc("tools/call", {"name": "place_order", "arguments": {"symbol": "VOO"}})

        bundle = client.fetch_portfolio_bundle()
        assert len(bundle["accounts"]) == 1
        assert bundle["positions"][0]["symbol"] == "VOO"
