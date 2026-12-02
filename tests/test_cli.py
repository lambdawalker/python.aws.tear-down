import json

import pytest

from aws_tear_down import (
    InventoryError,
    InventoryResult,
    Resource,
    ScanCoverage,
    ScanIssue,
    cli,
)

ACCOUNT = "123456789012"
REGION = "us-east-1"


def test_inventory_options_and_json_output(monkeypatch, capsys):
    view_arn = (
        f"arn:aws:resource-explorer-2:{REGION}:{ACCOUNT}:view/example/"
        "00000000-0000-4000-8000-000000000001"
    )
    result = InventoryResult(
        account_id=ACCOUNT,
        partition="aws",
        regions=(REGION, "us-west-2"),
        resources=(Resource(ACCOUNT, "AWS::S3::Bucket", "example-bucket"),),
        issues=(),
        coverage=(ScanCoverage("native", None, "ListBuckets", "succeeded", 1),),
    )

    def list_resources(**options):
        assert options == {
            "profile_name": "audit",
            "regions": [REGION, "us-west-2"],
            "expected_account_id": ACCOUNT,
            "home_region": "us-west-2",
            "sources": ["native", "resource-explorer"],
            "cloud_control_types": ["AWS::S3::Bucket", "AWS::DataSync::Agent"],
            "explorer_view_arn": view_arn,
            "max_workers": 4,
        }
        return result

    monkeypatch.setattr(cli, "list_resources", list_resources)

    exit_code = cli.main(
        [
            "--profile",
            "audit",
            "--region",
            REGION,
            "--region",
            "us-west-2",
            "--expected-account-id",
            ACCOUNT,
            "--home-region",
            "us-west-2",
            "--source",
            "native",
            "--source",
            "resource-explorer",
            "--cloud-control-type",
            "AWS::S3::Bucket",
            "--cloud-control-type",
            "AWS::DataSync::Agent",
            "--explorer-view-arn",
            view_arn,
            "--max-workers",
            "4",
        ]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert json.loads(captured.out) == json.loads(json.dumps(result.to_dict()))
    assert captured.err == ""


def test_partial_inventory_keeps_json_stdout_and_uses_library_defaults(
    monkeypatch, capsys
):
    result = InventoryResult(
        account_id=ACCOUNT,
        partition="aws",
        regions=(REGION,),
        resources=(Resource(ACCOUNT, "AWS::S3::Bucket", "example-bucket"),),
        issues=(ScanIssue("native", None, "ListRoles", "AccessDenied", "Denied"),),
        coverage=(
            ScanCoverage("native", None, "ListBuckets", "succeeded", 1),
            ScanCoverage("native", None, "ListRoles", "failed", 0),
        ),
    )

    monkeypatch.setattr(cli, "list_resources", lambda: result)

    exit_code = cli.main([])
    captured = capsys.readouterr()

    assert exit_code == 3
    assert json.loads(captured.out) == json.loads(json.dumps(result.to_dict()))
    assert "partial" in captured.err.lower()


@pytest.mark.parametrize("error_type", [InventoryError, ValueError])
def test_inventory_error_is_written_to_stderr(monkeypatch, capsys, error_type):
    def list_resources(**_options):
        raise error_type("inventory failed")

    monkeypatch.setattr(cli, "list_resources", list_resources)

    exit_code = cli.main([])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert "inventory failed" in captured.err


def test_invalid_arguments_stop_before_inventory(monkeypatch, capsys):
    def list_resources(**_options):
        pytest.fail("Inventory ran with invalid arguments")

    monkeypatch.setattr(cli, "list_resources", list_resources)

    with pytest.raises(SystemExit) as error:
        cli.main(["--max-workers", "invalid"])
    captured = capsys.readouterr()

    assert error.value.code == 2
    assert captured.out == ""
    assert "--max-workers" in captured.err


def test_web_starts_dashboard_with_profile_as_a_preference(monkeypatch):
    from aws_tear_down import _web

    calls = []
    monkeypatch.setattr(
        _web,
        "serve_dashboard",
        lambda options, **settings: calls.append((options, settings)),
    )
    monkeypatch.setattr(
        cli, "list_resources", lambda **_: pytest.fail("Unexpected scan")
    )

    assert (
        cli.main(["--web", "--no-open", "--profile", "cleanup", "--region", REGION])
        == 0
    )
    assert calls == [
        (
            {"regions": [REGION]},
            {"preferred_profile": "cleanup", "port": 0, "open_browser": False},
        )
    ]
