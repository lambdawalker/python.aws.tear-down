import boto3
import pytest
from botocore.stub import Stubber

from aws_tear_down import Resource
from aws_tear_down._explorer import jobs
from aws_tear_down._scan import ClientPool, client

ACCOUNT = "123456789012"
REGION = "us-east-1"
REPLICA = "us-west-2"
VIEW = f"arn:aws:resource-explorer-2:{REGION}:{ACCOUNT}:view/inventory/example"
INDEX = f"arn:aws:resource-explorer-2:{REGION}:{ACCOUNT}:index/example"


@pytest.fixture
def explorer():
    session = ClientPool(
        boto3.Session(
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
            region_name=REGION,
        )
    )
    with Stubber(client(session, "resource-explorer-2", REGION)) as stub:
        yield session, stub
        stub.assert_no_pending_responses()


def test_missing_user_owned_index_prevents_resource_query(explorer):
    session, stub = explorer
    stub.add_response("list_indexes", {"Indexes": []}, {"Regions": [REGION]})

    job = next(jobs((REGION,), REGION, ACCOUNT, "aws", None))
    issues = list(job.collect(session))

    assert [(issue.operation, issue.code) for issue in issues] == [
        ("ListIndexes", "MissingIndex")
    ]


def test_default_aggregator_keeps_results_after_a_later_page_fails(explorer):
    session, stub = explorer
    stub.add_response(
        "list_indexes",
        {"Indexes": [{"Arn": INDEX, "Region": REGION, "Type": "AGGREGATOR"}]},
        {"Regions": [REGION]},
    )
    stub.add_response(
        "get_index",
        {
            "Arn": INDEX,
            "Type": "AGGREGATOR",
            "State": "ACTIVE",
            "ReplicatingFrom": [REPLICA],
        },
        {},
    )
    stub.add_response("get_default_view", {"ViewArn": VIEW}, {})
    stub.add_response(
        "get_view",
        {"View": {"ViewArn": VIEW, "Filters": {"FilterString": "service:ec2"}}},
        {"ViewArn": VIEW},
    )
    replica_arn = f"arn:aws:ec2:{REPLICA}:{ACCOUNT}:instance/i-replica"
    global_arn = f"arn:aws:iam::{ACCOUNT}:role/global"
    foreign_account = "000000000001"
    excluded_region = "us-west-1"
    params = {
        "ViewArn": VIEW,
        "Filters": {"FilterString": f"accountid:{ACCOUNT} region:{REPLICA},global"},
        "MaxResults": 100,
    }
    stub.add_response(
        "list_resources",
        {
            "NextToken": "page-two",
            "Resources": [
                {
                    "Arn": replica_arn,
                    "OwningAccountId": ACCOUNT,
                    "Region": REPLICA,
                    "ResourceType": "ec2:instance",
                },
                {
                    "Arn": global_arn,
                    "OwningAccountId": ACCOUNT,
                    "Region": "global",
                    "ResourceType": "iam:role",
                },
                {
                    "Arn": f"arn:aws:ec2:{REPLICA}:{foreign_account}:instance/i-foreign",
                    "OwningAccountId": foreign_account,
                    "Region": REPLICA,
                    "ResourceType": "ec2:instance",
                },
                {
                    "Arn": f"arn:aws:ec2:{excluded_region}:{ACCOUNT}:instance/i-excluded",
                    "OwningAccountId": ACCOUNT,
                    "Region": excluded_region,
                    "ResourceType": "ec2:instance",
                },
            ],
        },
        params,
    )
    stub.add_client_error(
        "list_resources",
        "AccessDeniedException",
        expected_params={**params, "NextToken": "page-two"},
    )

    global_job = next(
        job
        for job in jobs((REPLICA,), REPLICA, ACCOUNT, "aws", None)
        if job.region == REGION
    )
    rows = list(global_job.collect(session))

    assert [(row.arn, row.region) for row in rows if isinstance(row, Resource)] == [
        (replica_arn, REPLICA),
        (global_arn, None),
    ]
    assert [
        (row.operation, row.code) for row in rows if not isinstance(row, Resource)
    ] == [
        ("GetView", "FilteredView"),
        ("ListResources", "AccessDeniedException"),
    ]


def test_view_region_must_match_its_partition(explorer):
    session, _ = explorer
    wrong_region = VIEW.replace(REGION, "cn-north-1")
    job = next(jobs((REGION,), REGION, ACCOUNT, "aws", wrong_region))
    issues = list(job.collect(session))

    assert [issue.code for issue in issues] == ["InvalidViewArn"]
