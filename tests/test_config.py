import json
from unittest.mock import patch

import boto3
import pytest
from botocore.stub import Stubber

from aws_tear_down import _config
from aws_tear_down.models import Resource, ScanIssue

ACCOUNT_ID = "123456789012"
REGION = "us-west-2"


@pytest.fixture
def config_jobs():
    session = boto3.Session(
        aws_access_key_id="testing", aws_secret_access_key="testing", region_name=REGION
    )
    api = session.client("config")
    jobs = {job.operation: job for job in _config.jobs((REGION,), ACCOUNT_ID, "aws")}
    with patch.object(session, "client", return_value=api), Stubber(api) as stubber:
        yield session, jobs, stubber
        stubber.assert_no_pending_responses()


def config_result(resource_type, resource_id, **properties):
    return json.dumps(
        {
            "accountId": ACCOUNT_ID,
            "awsRegion": REGION,
            "resourceType": resource_type,
            "resourceId": resource_id,
            **properties,
        }
    )


def test_config_queries_all_pages_and_keeps_owned_resource_identities(config_jobs):
    session, jobs, stubber = config_jobs
    expression = (
        "SELECT resourceType, resourceId, resourceName, arn, accountId, awsRegion, "
        "resourceCreationTime"
    )
    stubber.add_response(
        "select_resource_config",
        {
            "Results": [
                config_result(
                    "AWS::S3::Bucket",
                    "owned",
                    arn="arn:aws:s3:::owned",
                    resourceCreationTime="2024-01-01T03:00:00+03:00",
                    configurationItemCaptureTime="2024-02-01T00:00:00Z",
                ),
                config_result("AWS::S3::Bucket", "foreign", accountId="234567890123"),
            ],
            "NextToken": "page-2",
        },
        {"Expression": expression},
    )
    stubber.add_response(
        "select_resource_config",
        {
            "Results": [
                "{invalid-json",
                config_result(
                    "AWS::RDS::GlobalCluster",
                    "cluster-main",
                    arn=f"arn:aws:rds::{ACCOUNT_ID}:global-cluster:cluster-main",
                    resourceName="aurora-main",
                    configurationItemCaptureTime="2024-03-01T00:00:00Z",
                ),
                config_result(
                    "AWS::SQS::Queue",
                    "foreign-arn",
                    arn=f"arn:aws:sqs:{REGION}:234567890123:foreign-arn",
                ),
                config_result(
                    "AWS::Example::GlobalThing",
                    "global-1",
                    awsRegion="global",
                    resourceCreationTime="malformed",
                ),
            ],
        },
        {"Expression": expression, "NextToken": "page-2"},
    )

    items = list(jobs["SelectResourceConfig"].collect(session))

    resources = [item for item in items if isinstance(item, Resource)]
    assert [(item.resource_id, item.region, item.name) for item in resources] == [
        ("owned", REGION, None),
        ("cluster-main", None, "aurora-main"),
        ("global-1", None, None),
    ]
    assert all(item.sources == ("config",) for item in resources)
    assert [item.created_at for item in resources] == [
        "2024-01-01T00:00:00Z",
        None,
        None,
    ]
    assert [item.code for item in items if isinstance(item, ScanIssue)] == [
        "UnverifiedOwner",
        "InvalidConfigResult",
        "UnverifiedOwner",
    ]


@pytest.mark.parametrize(
    ("statuses", "code"),
    [
        ([], "RecorderMissing"),
        ([{"name": "default", "recording": False}], "RecorderStopped"),
    ],
)
def test_config_reports_missing_or_stopped_recorder(config_jobs, statuses, code):
    session, jobs, stubber = config_jobs
    stubber.add_response(
        "describe_configuration_recorder_status",
        {"ConfigurationRecordersStatus": statuses},
        {},
    )

    issues = list(jobs["DescribeConfigurationRecorderStatus"].collect(session))

    assert [issue.code for issue in issues] == [code]


def test_config_reports_restricted_and_daily_recording(config_jobs):
    session, jobs, stubber = config_jobs
    stubber.add_response(
        "describe_configuration_recorders",
        {
            "ConfigurationRecorders": [
                {
                    "name": "default",
                    "recordingGroup": {
                        "allSupported": False,
                        "resourceTypes": ["AWS::EC2::Instance"],
                        "recordingStrategy": {"useOnly": "INCLUSION_BY_RESOURCE_TYPES"},
                    },
                    "recordingMode": {"recordingFrequency": "DAILY"},
                },
            ]
        },
        {},
    )

    issues = list(jobs["DescribeConfigurationRecorders"].collect(session))

    assert [issue.code for issue in issues] == [
        "LimitedRecordingScope",
        "DailyRecording",
    ]
