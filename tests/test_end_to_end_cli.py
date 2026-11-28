"""End-to-end CLI tests covering Phase 0, Phase 1, and Phase 2 commands."""

import json
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from investment_agent.cli import main


def test_cli_validate_constitution() -> None:
    buf = StringIO()
    with patch("sys.stdout", buf):
        exit_code = main(["validate-constitution"])
    assert exit_code == 0
    payload = json.loads(buf.getvalue())
    assert payload["status"] == "VALID"
    assert payload["execution_mode"] == "RECOMMEND_ONLY"
    assert payload["active_brokers"] == ["robinhood"]


def test_cli_update_constitution_on_temp_file(tmp_path: Path) -> None:
    cfg = tmp_path / "constitution.yaml"
    cfg.write_text(
        Path("config/investment_constitution.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    buf = StringIO()
    with patch("sys.stdout", buf):
        exit_code = main(
            [
                "update-constitution",
                "--config",
                str(cfg),
                "--param",
                "dca_amount_usd",
                "--value",
                "1600",
                "--reason",
                "CLI update test",
            ]
        )
    assert exit_code == 0
    payload = json.loads(buf.getvalue())
    assert payload["value"] == 1600


def test_cli_demo_end_to_end() -> None:
    buf = StringIO()
    with patch("sys.stdout", buf):
        exit_code = main(["demo"])
    assert exit_code == 0
    payload = json.loads(buf.getvalue())
    assert payload["dq_status"] == "passed"
    assert payload["reconciliation_passed"] is True
    assert payload["net_liquidation_value"] == "300000.0000"
    assert payload["net_external_contributions"] == "15000.00"
    assert payload["internal_transfer_pairs_detected"] == 1
    symbols = {item["symbol"]: item for item in payload["aggregated_positions"]}
    assert symbols["VOO"]["total_quantity"] == "300"
    assert sorted(symbols["VOO"]["accounts"]) == ["fidelity_Z10000001", "robinhood_RH-9001"]


def test_cli_daily_briefing_and_pre_trade_challenge(tmp_path: Path) -> None:
    buf = StringIO()
    with patch("sys.stdout", buf):
        exit_code = main(["daily-briefing", "--source", "csv", "--dry-run"])
    assert exit_code == 0
    payload = json.loads(buf.getvalue())
    assert payload["active_brokers"] == ["robinhood"]
    assert payload["net_liquidation_value"] == "110000.0000"
    assert payload["dq_status"] == "passed"
    assert payload["email_sent"] is False
    assert any("MSFT" in w for w in payload["ips_warnings"])

    chal_buf = StringIO()
    with patch("sys.stdout", chal_buf):
        chal_code = main(["pre-trade-challenge", "--symbol", "MSFT", "--action", "Buy"])
    assert chal_code == 0
    chal_payload = json.loads(chal_buf.getvalue())
    assert len(chal_payload["questions"]) == 5

    dec_buf = StringIO()
    journal_path = tmp_path / "journal.jsonl"
    with patch("sys.stdout", dec_buf):
        dec_code = main(
            [
                "record-decision",
                "--symbol",
                "MSFT",
                "--state",
                "deferred_with_reminder",
                "--reminder",
                "Wait until MSFT weight drops below 15%",
                "--journal",
                str(journal_path),
            ]
        )
    assert dec_code == 0
    assert journal_path.exists()
