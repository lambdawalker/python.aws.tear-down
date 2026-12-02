import json

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from aws_tear_down import InventoryError, Resource, list_resources
from aws_tear_down._scan import Job
from aws_tear_down.inventory import _config, _native

ACCOUNT = "123456789012"
REGION = "us-east-1"
BUCKET = "arn:aws:s3:::example-bucket"


@pytest.fixture
def aws(monkeypatch):
    session = boto3.Session(
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
        region_name=REGION,
    )
    stubbed_clients = {
        key: session.client(key)
        for key in ("sts", "ec2", "account", "resourcegroupstaggingapi", "cloudcontrol")
    }
    monkeypatch.setattr(
        session, "client", lambda service_name, **_: stubbed_clients[service_name]
    )
    stubs = {name: Stubber(api) for name, api in stubbed_clients.items()}
    with (
        stubs["sts"],
        stubs["ec2"],
        stubs["account"],
        stubs["resourcegroupstaggingapi"],
        stubs["cloudcontrol"],
    ):
        stubs["sts"].add_response(
            "get_caller_identity",
            {"Account": ACCOUNT, "Arn": f"arn:aws:iam::{ACCOUNT}:user/example"},
            {},
        )
        yield session, stubs
        for stub in stubs.values():
            stub.assert_no_pending_responses()


def test_region_discovery_falls_back_and_paginates(aws, monkeypatch):
    session, stubs = aws
    stubs["ec2"].add_client_error(
        "describe_regions",
        "UnauthorizedOperation",
        expected_params={"AllRegions": False},
    )
    params = {"RegionOptStatusContains": ["ENABLED", "ENABLED_BY_DEFAULT"]}
    stubs["account"].add_response(
        "list_regions",
        {"Regions": [{"RegionName": "us-west-2"}], "NextToken": "token"},
        params,
    )
    stubs["account"].add_response(
        "list_regions",
        {"Regions": [{"RegionName": REGION}]},
        {**params, "NextToken": "token"},
    )
    monkeypatch.setattr(_native, "jobs", lambda *args: ())
    result = list_resources(session=session, sources=("native",))
    assert result.regions == (REGION, "us-west-2")
    assert not result.partial


def test_account_mismatch_stops_before_scanning(aws):
    session, _ = aws
    with pytest.raises(InventoryError, match=f"resolve to account {ACCOUNT}"):
        list_resources(session=session, expected_account_id="000000000001")


def test_unknown_region_scope_requires_explicit_selection(aws):
    session, stubs = aws
    stubs["ec2"].add_client_error("describe_regions", "UnauthorizedOperation")
    stubs["account"].add_client_error("list_regions", "AccessDeniedException")
    with pytest.raises(InventoryError, match="Could not discover enabled AWS regions"):
        list_resources(session=session)


def test_combines_sources_and_preserves_partial_pages(aws, monkeypatch):
    session, stubs = aws
    tagging = stubs["resourcegroupstaggingapi"]
    tagging.add_response(
        "get_resources",
        {
            "PaginationToken": "page-two",
            "ResourceTagMappingList": [{"ResourceARN": BUCKET}],
        },
        {},
    )
    tagging.add_client_error(
        "get_resources",
        "AccessDeniedException",
        expected_params={"PaginationToken": "page-two"},
    )

    def native(_session):
        for arn in (
            f"arn:aws:sns:{REGION}:000000000001:foreign-topic",
            "arn:aws-cn:s3:::wrong-partition",
        ):
            yield Resource(
                ACCOUNT, "AWS::SNS::Topic", arn, REGION, arn, sources=("native",)
            )
        yield Resource(
            ACCOUNT,
            "AWS::S3::Bucket",
            "other-region",
            "us-west-2",
            "arn:aws:s3:::other-region",
            sources=("native",),
        )
        yield Resource(
            ACCOUNT,
            "AWS::S3::Bucket",
            "example-bucket",
            REGION,
            BUCKET,
            "example-bucket",
            ("native",),
        )

    def inaccessible(_session):
        raise ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Permission denied"}},
            "ListRoles",
        )

    monkeypatch.setattr(
        _native,
        "jobs",
        lambda *args: (
            Job("native", None, "ListBuckets", native),
            Job("native", None, "ListRoles", inaccessible),
        ),
    )
    result = list_resources(
        session=session, sources=("native", "tagging"), regions=(REGION,)
    )
    assert result.partial
    assert len(result.resources) == 1
    assert result.resources[0].arn == BUCKET
    assert result.resources[0].resource_type == "AWS::S3::Bucket"
    assert result.resources[0].sources == ("native", "tagging")
    assert [row.status for row in result.coverage] == ["succeeded", "failed", "partial"]
    assert {issue.code for issue in result.issues} == {
        "AccessDenied",
        "AccessDeniedException",
    }
    assert json.loads(json.dumps(result.to_dict()))["partial"] is True


def test_merging_inventory_sources_retains_a_known_creation_time(aws, monkeypatch):
    session, _ = aws
    created_at = "2024-01-01T00:00:00Z"

    def native(_session):
        yield Resource(
            ACCOUNT,
            "AWS::S3::Bucket",
            "example-bucket",
            REGION,
            BUCKET,
            "Native name",
            ("native",),
        )

    def config(_session):
        yield Resource(
            ACCOUNT,
            "AWS::S3::Bucket",
            "example-bucket",
            REGION,
            BUCKET,
            "Config name",
            ("config",),
            created_at,
        )

    monkeypatch.setattr(
        _native, "jobs", lambda *args: (Job("native", None, "ListBuckets", native),)
    )
    monkeypatch.setattr(
        _config,
        "jobs",
        lambda *args: (Job("config", REGION, "SelectResourceConfig", config),),
    )
    result = list_resources(
        session=session, sources=("native", "config"), regions=(REGION,)
    )

    assert len(result.resources) == 1
    assert result.resources[0].name == "Native name"
    assert result.resources[0].sources == ("config", "native")
    assert result.to_dict()["resources"][0]["created_at"] == created_at


def test_opt_in_cloud_control_pagination(aws):
    session, stubs = aws
    resource_type = "AWS::DataSync::Agent"
    cloud_control = stubs["cloudcontrol"]
    cloud_control.add_response(
        "list_resources",
        {"TypeName": resource_type, "ResourceDescriptions": [], "NextToken": "next"},
        {"TypeName": resource_type},
    )
    arn = f"arn:aws:datasync:{REGION}:{ACCOUNT}:agent/agent-123"
    cloud_control.add_response(
        "list_resources",
        {
            "TypeName": resource_type,
            "ResourceDescriptions": [
                {"Identifier": arn, "Properties": "{}"},
                {"Identifier": arn.replace(REGION, "us-west-2")},
            ],
        },
        {"TypeName": resource_type, "NextToken": "next"},
    )

    result = list_resources(
        session=session,
        regions=[REGION],
        sources=(),
        cloud_control_types=[resource_type],
    )
    assert result.resources[0].arn == arn
    assert result.resources[0].sources == ("cloud-control",)
    assert result.coverage[0].resource_count == 1
    assert not result.partial
