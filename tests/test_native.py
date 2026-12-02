from datetime import datetime, timezone
from types import SimpleNamespace

import boto3
from botocore.stub import Stubber

from aws_tear_down._native import jobs
from aws_tear_down.models import Resource, ScanIssue

ACCOUNT = "123456789012"
REGION = "us-east-1"
CREATION_TIME = datetime(2024, 1, 1, tzinfo=timezone.utc)
CREATION_TIME_ISO = "2024-01-01T00:00:00Z"


def _collect(aws, operation):
    job = next(
        item
        for item in jobs((REGION,), REGION, ACCOUNT, "aws")
        if item.operation == operation
    )
    session = SimpleNamespace(client=lambda service_name, **kwargs: aws)
    return list(job.collect(session))


def _aws_client(service):
    return boto3.client(
        service,
        region_name=REGION,
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )


def test_s3_buckets_paginate_and_keep_unresolved_bucket_regions():
    aws = _aws_client("s3")
    with Stubber(aws) as stub:
        stub.add_response(
            "list_buckets",
            {
                "Buckets": [
                    {
                        "Name": "known-region",
                        "BucketRegion": REGION,
                        "CreationDate": CREATION_TIME,
                    },
                    {"Name": "unknown-region"},
                ],
                "ContinuationToken": "next-page",
            },
            {"MaxBuckets": 1000},
        )
        stub.add_client_error(
            "head_bucket",
            service_error_code="AccessDenied",
            service_message="Access denied",
            http_status_code=403,
            expected_params={
                "Bucket": "unknown-region",
                "ExpectedBucketOwner": ACCOUNT,
            },
        )
        stub.add_response(
            "list_buckets",
            {
                "Buckets": [
                    {"Name": "outside-scope", "BucketRegion": "us-west-2"},
                    {"Name": "region-from-header"},
                ]
            },
            {"MaxBuckets": 1000, "ContinuationToken": "next-page"},
        )
        stub.add_client_error(
            "head_bucket",
            service_error_code="AccessDenied",
            service_message="Access denied",
            http_status_code=403,
            expected_params={
                "Bucket": "region-from-header",
                "ExpectedBucketOwner": ACCOUNT,
            },
            response_meta={"HTTPHeaders": {"x-amz-bucket-region": REGION}},
        )

        result = _collect(aws, "s3.list_buckets")
        stub.assert_no_pending_responses()

    resources = {
        resource.resource_id: resource
        for resource in result
        if isinstance(resource, Resource)
    }
    assert {name: resource.region for name, resource in resources.items()} == {
        "known-region": REGION,
        "unknown-region": None,
        "region-from-header": REGION,
    }
    assert resources["known-region"].arn == "arn:aws:s3:::known-region"
    assert resources["known-region"].created_at == CREATION_TIME_ISO
    assert resources["unknown-region"].created_at is None
    issues = [issue for issue in result if isinstance(issue, ScanIssue)]
    assert [(issue.operation, issue.code) for issue in issues] == [
        ("s3.head_bucket(unknown-region)", "AccessDenied")
    ]


def test_firehose_uses_last_stream_name_to_fetch_next_page():
    aws = _aws_client("firehose")
    with Stubber(aws) as stub:
        stub.add_response(
            "list_delivery_streams",
            {"DeliveryStreamNames": ["first"], "HasMoreDeliveryStreams": True},
            {},
        )
        stub.add_response(
            "list_delivery_streams",
            {"DeliveryStreamNames": ["second"], "HasMoreDeliveryStreams": False},
            {"ExclusiveStartDeliveryStreamName": "first"},
        )

        result = _collect(aws, "firehose.list_delivery_streams")
        stub.assert_no_pending_responses()

    assert [resource.arn for resource in result] == [
        f"arn:aws:firehose:{REGION}:{ACCOUNT}:deliverystream/{name}"
        for name in ("first", "second")
    ]


def test_ec2_subnet_inventory_excludes_shared_subnets():
    aws = _aws_client("ec2")
    with Stubber(aws) as stub:
        stub.add_response(
            "describe_subnets",
            {
                "Subnets": [
                    {"SubnetId": "subnet-owned", "OwnerId": ACCOUNT},
                    {"SubnetId": "subnet-shared", "OwnerId": "210987654321"},
                ]
            },
            {"MaxResults": 100},
        )

        result = _collect(aws, "ec2.describe_subnets")
        stub.assert_no_pending_responses()

    assert [resource.arn for resource in result] == [
        f"arn:aws:ec2:{REGION}:{ACCOUNT}:subnet/subnet-owned"
    ]


def test_ec2_instances_use_initial_launch_date():
    aws = _aws_client("ec2")
    last_launch = datetime(2024, 2, 1, tzinfo=timezone.utc)
    with Stubber(aws) as stub:
        stub.add_response(
            "describe_instances",
            {
                "Reservations": [
                    {
                        "Instances": [
                            {
                                "InstanceId": "i-initial",
                                "LaunchTime": last_launch,
                                "NetworkInterfaces": [
                                    {
                                        "Attachment": {
                                            "DeviceIndex": 1,
                                            "AttachTime": last_launch,
                                        }
                                    },
                                    {
                                        "Attachment": {
                                            "DeviceIndex": 0,
                                            "AttachTime": CREATION_TIME,
                                        }
                                    },
                                ],
                            },
                            {"InstanceId": "i-unknown", "LaunchTime": last_launch},
                        ]
                    }
                ]
            },
        )

        result = _collect(aws, "ec2.describe_instances")
        stub.assert_no_pending_responses()

    assert [resource.created_at for resource in result] == [CREATION_TIME_ISO, None]


def test_cloudformation_stack_uses_creation_time():
    aws = _aws_client("cloudformation")
    with Stubber(aws) as stub:
        stub.add_response(
            "list_stacks",
            {
                "StackSummaries": [
                    {
                        "StackId": f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/test/example",
                        "StackName": "test",
                        "CreationTime": CREATION_TIME,
                        "LastUpdatedTime": datetime(2024, 2, 1, tzinfo=timezone.utc),
                        "StackStatus": "UPDATE_COMPLETE",
                    }
                ]
            },
            {},
        )

        result = _collect(aws, "cloudformation.list_stacks")
        stub.assert_no_pending_responses()

    assert result[0].created_at == CREATION_TIME_ISO


def test_log_group_creation_time_uses_milliseconds():
    aws = _aws_client("logs")
    with Stubber(aws) as stub:
        stub.add_response(
            "describe_log_groups",
            {"logGroups": [{"logGroupName": "test", "creationTime": 1704067200123}]},
            {},
        )

        result = _collect(aws, "logs.describe_log_groups")
        stub.assert_no_pending_responses()

    assert result[0].created_at == "2024-01-01T00:00:00.123000Z"


def test_lambda_function_without_creation_time_remains_unknown():
    aws = _aws_client("lambda")
    with Stubber(aws) as stub:
        stub.add_response(
            "list_functions",
            {
                "Functions": [
                    {"FunctionName": "test", "LastModified": CREATION_TIME_ISO}
                ]
            },
            {},
        )

        result = _collect(aws, "lambda.list_functions")
        stub.assert_no_pending_responses()

    assert result[0].created_at is None


def test_lambda_layer_version_uses_its_creation_date():
    aws = _aws_client("lambda")
    arn = f"arn:aws:lambda:{REGION}:{ACCOUNT}:layer:test"
    with Stubber(aws) as stub:
        stub.add_response(
            "list_layers",
            {"Layers": [{"LayerName": "test", "LayerArn": arn}]},
            {},
        )
        stub.add_response(
            "list_layer_versions",
            {
                "LayerVersions": [
                    {
                        "LayerVersionArn": f"{arn}:1",
                        "Version": 1,
                        "CreatedDate": "2024-01-01T03:00:00.237+0300",
                    }
                ]
            },
            {"LayerName": "test"},
        )

        result = _collect(aws, "lambda.list_layer_versions")
        stub.assert_no_pending_responses()

    assert result[0].created_at == "2024-01-01T00:00:00.237000Z"


def test_kinesis_streams_keep_names_with_and_without_summaries():
    aws = _aws_client("kinesis")
    arn = f"arn:aws:kinesis:{REGION}:{ACCOUNT}:stream/dated"
    with Stubber(aws) as stub:
        stub.add_response(
            "list_streams",
            {
                "HasMoreStreams": True,
                "NextToken": "second-page",
                "StreamNames": ["dated"],
                "StreamSummaries": [
                    {
                        "StreamName": "dated",
                        "StreamARN": arn,
                        "StreamStatus": "ACTIVE",
                        "StreamCreationTimestamp": CREATION_TIME,
                    }
                ],
            },
            {},
        )
        stub.add_response(
            "list_streams",
            {"HasMoreStreams": False, "StreamNames": ["undated"]},
            {"NextToken": "second-page"},
        )

        result = _collect(aws, "kinesis.list_streams")
        stub.assert_no_pending_responses()

    assert [(resource.resource_id, resource.created_at) for resource in result] == [
        ("dated", CREATION_TIME_ISO),
        ("undated", None),
    ]
