from types import SimpleNamespace

import boto3
from botocore.stub import Stubber

from aws_tear_down._native import jobs
from aws_tear_down.models import Resource, ScanIssue

ACCOUNT = "123456789012"
REGION = "us-east-1"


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
                    {"Name": "known-region", "BucketRegion": REGION},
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
