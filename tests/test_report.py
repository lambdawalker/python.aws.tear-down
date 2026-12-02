import json
import re
from dataclasses import replace
from pathlib import Path

import pytest

from aws_tear_down import InventoryError, InventoryResult, Resource, ScanIssue, cli
from aws_tear_down._report import render_html

ACCOUNT = "123456789012"
REGION = "us-east-1"


@pytest.fixture
def inventory():
    return InventoryResult(
        account_id=ACCOUNT,
        partition="aws",
        regions=(REGION,),
        resources=(Resource(ACCOUNT, "AWS::S3::Bucket", "example-bucket"),),
        issues=(),
        coverage=(),
    )


def embedded_json(html):
    script = re.search(
        r"""<script\b[^>]*\btype=["']application/json["'][^>]*>(.*?)</script>""",
        html,
        flags=re.DOTALL,
    )
    assert script is not None
    return script[1]


def test_render_html_preserves_data_without_exposing_inline_markup(inventory):
    resource_id = (
        "</ScRiPt><script>alert('unsafe')</script> & "
        "__INVENTORY_CSS__ __INVENTORY_JS__ __INVENTORY_DATA__ ☃"
    )
    inventory = replace(
        inventory, resources=(replace(inventory.resources[0], resource_id=resource_id),)
    )

    payload = embedded_json(render_html(inventory))

    assert json.loads(payload)["resources"][0]["resource_id"] == resource_id
    assert all(character not in payload for character in "<>&")


def test_render_html_accepts_an_empty_dashboard():
    assert json.loads(embedded_json(render_html(None))) is None


@pytest.mark.parametrize("partial", [False, True])
def test_cli_writes_html_alongside_json(
    inventory, monkeypatch, tmp_path, capsys, partial
):
    if partial:
        inventory = replace(
            inventory,
            issues=(
                ScanIssue("native", REGION, "ListRoles", "AccessDenied", "Denied"),
            ),
        )

    def list_resources(**options):
        assert options == {"profile_name": "audit"}
        return inventory

    monkeypatch.setattr(cli, "list_resources", list_resources)
    monkeypatch.chdir(tmp_path)

    path = tmp_path / "inventory report.html"
    exit_code = cli.main(["--html", path.name, "--profile", "audit"])
    captured = capsys.readouterr()

    assert exit_code == (3 if partial else 0)
    assert str(path) in captured.err
    assert ("Partial inventory" in captured.err) == partial
    payload = json.loads(embedded_json(path.read_text(encoding="utf-8")))
    expected = json.loads(json.dumps(inventory.to_dict()))
    assert payload == json.loads(captured.out) == expected


def test_invalid_html_destination_stops_before_scan(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "list_resources", lambda: pytest.fail("Inventory ran"))

    exit_code = cli.main(["--html", str(tmp_path)])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert "must be a regular file" in captured.err


def test_failed_scan_preserves_existing_html_report(monkeypatch, tmp_path, capsys):
    def fail_inventory():
        raise InventoryError("inventory failed")

    monkeypatch.setattr(cli, "list_resources", fail_inventory)
    path = tmp_path / "inventory.html"
    path.write_text("existing report", encoding="utf-8")

    exit_code = cli.main(["--html", str(path)])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert "inventory failed" in captured.err
    assert path.read_text(encoding="utf-8") == "existing report"


def test_failed_export_preserves_existing_report_and_json(
    inventory, monkeypatch, tmp_path, capsys
):
    def fail_replace(_path, _target):
        raise OSError("destination unavailable")

    monkeypatch.setattr(cli, "list_resources", lambda: inventory)
    monkeypatch.setattr(Path, "replace", fail_replace)
    path = tmp_path / "inventory.html"
    path.write_text("existing report", encoding="utf-8")

    exit_code = cli.main(["--html", str(path)])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert json.loads(captured.out)["account_id"] == ACCOUNT
    assert "destination unavailable" in captured.err
    assert path.read_text(encoding="utf-8") == "existing report"
    assert list(tmp_path.iterdir()) == [path]
