from dataclasses import replace
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from aws_tear_down._delete import DeletionBlocked, deletion_action
from aws_tear_down.models import Resource

ACCOUNT = "123456789012"
REGION = "us-east-1"


def _arn(service, path, *, account=ACCOUNT, region=REGION, partition="aws"):
    return f"arn:{partition}:{service}:{region}:{account}:{path}"


def _resource(kind, identifier, arn, *, region=REGION):
    return Resource(
        ACCOUNT, f"AWS::{kind}", identifier, region, arn, sources=("native",)
    )


@pytest.fixture(scope="module")
def boto_session():
    return boto3.Session(aws_access_key_id="test", aws_secret_access_key="test")


def _session_for(aws, service, region=REGION):
    def client(service_name, *, region_name, config):
        assert service_name == service
        assert region_name == region
        assert config.retries == {"mode": "standard", "total_max_attempts": 1}
        assert config.ignore_configured_endpoint_urls
        return aws

    return SimpleNamespace(client=client)


S3_BUCKET = _resource("S3::Bucket", "empty.bucket", "arn:aws:s3:::empty.bucket")
LAMBDA_ARN = _arn("lambda", "function:hello")
LAMBDA_FUNCTION = _resource("Lambda::Function", "hello", LAMBDA_ARN)
DYNAMO_ARN = _arn("dynamodb", "table/example")
DYNAMO_TABLE = _resource("DynamoDB::Table", "example", DYNAMO_ARN)
VOLUME_ID = "vol-01ab23cd456ef7890"
SNAPSHOT_ID = "snap-0123abcd"
GROUP_ID = "sg-01ab23cd456ef7890"
TOPIC_ARN = _arn("sns", "example.fifo")
QUEUE_URL = f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/work.fifo"
SQS_QUEUE = _resource("SQS::Queue", QUEUE_URL, _arn("sqs", "work.fifo"))
CERT_ID = "11111111-2222-3333-4444-555555555555"
CERT_ARN = _arn("acm", f"certificate/{CERT_ID}")
REPOSITORY = _resource(
    "ECR::Repository",
    "app/worker__example",
    _arn("ecr", "repository/app/worker__example"),
)
ROLE_ID = "testhost.app-acceptance-role-a0e3a3c"
ROLE_ARN = _arn("iam", f"role/{ROLE_ID}", region="")
IAM_ROLE = _resource("IAM::Role", ROLE_ID, ROLE_ARN, region=None)


@pytest.mark.parametrize(
    ("resource", "service", "operation", "parameters"),
    [
        (
            S3_BUCKET,
            "s3",
            "delete_bucket",
            {"Bucket": "empty.bucket", "ExpectedBucketOwner": ACCOUNT},
        ),
        (LAMBDA_FUNCTION, "lambda", "delete_function", {"FunctionName": LAMBDA_ARN}),
        (DYNAMO_TABLE, "dynamodb", "delete_table", {"TableName": DYNAMO_ARN}),
        (
            _resource("EC2::Volume", VOLUME_ID, _arn("ec2", f"volume/{VOLUME_ID}")),
            "ec2",
            "delete_volume",
            {"VolumeId": VOLUME_ID},
        ),
        (
            _resource(
                "EC2::Snapshot",
                SNAPSHOT_ID,
                _arn("ec2", f"snapshot/{SNAPSHOT_ID}", account=""),
            ),
            "ec2",
            "delete_snapshot",
            {"SnapshotId": SNAPSHOT_ID},
        ),
        (
            _resource(
                "EC2::SecurityGroup",
                GROUP_ID,
                _arn("ec2", f"security-group/{GROUP_ID}"),
            ),
            "ec2",
            "delete_security_group",
            {"GroupId": GROUP_ID},
        ),
        (SQS_QUEUE, "sqs", "delete_queue", {"QueueUrl": QUEUE_URL}),
        (
            _resource("SNS::Topic", "example.fifo", TOPIC_ARN),
            "sns",
            "delete_topic",
            {"TopicArn": TOPIC_ARN},
        ),
        (
            REPOSITORY,
            "ecr",
            "delete_repository",
            {
                "registryId": ACCOUNT,
                "repositoryName": "app/worker__example",
                "force": False,
            },
        ),
        (
            _resource(
                "Logs::LogGroup",
                "/aws/lambda/hello",
                _arn("logs", "log-group:/aws/lambda/hello"),
            ),
            "logs",
            "delete_log_group",
            {"logGroupName": "/aws/lambda/hello"},
        ),
        (
            _resource(
                "Events::EventBus", "test-bus", _arn("events", "event-bus/test-bus")
            ),
            "events",
            "delete_event_bus",
            {"Name": "test-bus"},
        ),
        (
            _resource("Events::Rule", "test-rule", _arn("events", "rule/test-rule")),
            "events",
            "delete_rule",
            {"Name": "test-rule", "EventBusName": _arn("events", "event-bus/default")},
        ),
        (
            _resource(
                "Events::Rule",
                "aws.partner/acme/app/test-rule",
                _arn("events", "rule/aws.partner/acme/app/test-rule"),
            ),
            "events",
            "delete_rule",
            {
                "Name": "test-rule",
                "EventBusName": _arn("events", "event-bus/aws.partner/acme/app"),
            },
        ),
        (
            _resource("CertificateManager::Certificate", CERT_ID, CERT_ARN),
            "acm",
            "delete_certificate",
            {"CertificateArn": CERT_ARN},
        ),
    ],
)
def test_deletion_calls_one_native_api_with_exact_target(
    boto_session, resource, service, operation, parameters
):
    action = deletion_action(resource, "aws")
    assert action is not None
    assert action.confirmation == (
        "work.fifo" if service == "sqs" else resource.resource_id
    )
    assert action.effect
    aws = boto_session.client(service, region_name=REGION)
    with Stubber(aws) as stub:
        if operation == "delete_table":
            stub.add_response(
                "describe_table",
                {"Table": {"TableArn": DYNAMO_ARN}},
                {"TableName": DYNAMO_ARN},
            )
            stub.add_client_error(
                "describe_global_table",
                service_error_code="GlobalTableNotFoundException",
                expected_params={"GlobalTableName": "example"},
            )
        stub.add_response(operation, {}, parameters)
        action.execute(_session_for(aws, service))
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    ("partition", "home_region", "role_path"),
    [
        ("aws", "us-west-2", ""),
        ("aws-cn", "cn-northwest-1", "teams/qa+ops@example.com/"),
        ("aws-us-gov", "us-gov-east-1", "service-role/"),
    ],
)
def test_iam_role_deletion_uses_role_name_and_partition_home_region(
    boto_session, partition, home_region, role_path
):
    arn = _arn("iam", f"role/{role_path}{ROLE_ID}", partition=partition, region="")
    action = deletion_action(replace(IAM_ROLE, arn=arn), partition)
    assert action is not None
    assert action.confirmation == ROLE_ID
    assert action.region is None
    assert action.permission_targets == (("iam:DeleteRole", arn),)
    aws = boto_session.client("iam", region_name=home_region)
    with Stubber(aws) as stub:
        stub.add_response("delete_role", {}, {"RoleName": ROLE_ID})
        action.execute(_session_for(aws, "iam", home_region), home_region=home_region)
        stub.assert_no_pending_responses()


def test_role_deletion_returns_attachment_conflict_without_detaching(boto_session):
    action = deletion_action(IAM_ROLE, "aws")
    assert action is not None
    aws = boto_session.client("iam", region_name=REGION)
    with Stubber(aws) as stub:
        stub.add_client_error(
            "delete_role",
            service_error_code="DeleteConflict",
            http_status_code=409,
            expected_params={"RoleName": ROLE_ID},
        )
        with pytest.raises(aws.exceptions.DeleteConflictException):
            action.execute(_session_for(aws, "iam"), home_region=REGION)
        stub.assert_no_pending_responses()


def test_delete_permission_targets_use_service_authorization_arns():
    dynamo = deletion_action(DYNAMO_TABLE, "aws")
    assert dynamo is not None
    assert dynamo.region == REGION
    assert dynamo.permission_targets == (
        ("dynamodb:DeleteTable", DYNAMO_ARN),
        ("dynamodb:DescribeTable", DYNAMO_ARN),
        (
            "dynamodb:DescribeGlobalTable",
            _arn("dynamodb", "global-table/example", region=""),
        ),
    )
    log_group_arn = _arn("logs", "log-group:/aws/lambda/hello")
    log_group = deletion_action(
        _resource("Logs::LogGroup", "/aws/lambda/hello", log_group_arn), "aws"
    )
    assert log_group is not None
    assert log_group.permission_targets == (
        ("logs:DeleteLogGroup", log_group_arn),
    )


@pytest.mark.parametrize(
    "resource",
    [
        replace(LAMBDA_FUNCTION, sources=("config", "resource-explorer")),
        replace(LAMBDA_FUNCTION, region=None),
        replace(LAMBDA_FUNCTION, region="us-west-2"),
        replace(LAMBDA_FUNCTION, resource_id="hello:live", arn=f"{LAMBDA_ARN}:live"),
        replace(LAMBDA_FUNCTION, arn=f"{LAMBDA_ARN}:1"),
        replace(LAMBDA_FUNCTION, arn=None),
        replace(
            LAMBDA_FUNCTION,
            arn=_arn("lambda", "function:hello", account="111122223333"),
        ),
        replace(
            LAMBDA_FUNCTION,
            account_id="12345",
            arn=_arn("lambda", "function:hello", account="12345"),
        ),
        replace(
            LAMBDA_FUNCTION, arn=_arn("lambda", "function:hello", partition="aws-cn")
        ),
        replace(LAMBDA_FUNCTION, arn=_arn("sns", "function:hello")),
        replace(LAMBDA_FUNCTION, resource_id="other-function"),
        replace(IAM_ROLE, region=REGION),
        replace(IAM_ROLE, sources=("resource-explorer",)),
        replace(IAM_ROLE, arn=_arn("iam", f"role/{ROLE_ID}")),
        replace(
            IAM_ROLE,
            arn=_arn("iam", f"role/{ROLE_ID}", account="111122223333", region=""),
        ),
        replace(
            IAM_ROLE,
            arn=_arn("iam", f"role/{ROLE_ID}", partition="aws-cn", region=""),
        ),
        replace(IAM_ROLE, arn=_arn("iam", f"role/invalid path/{ROLE_ID}", region="")),
        replace(
            IAM_ROLE,
            arn=_arn("iam", f"role/aws-service-role/test.amazonaws.com/{ROLE_ID}", region=""),
        ),
        replace(
            IAM_ROLE,
            arn=_arn("iam", f"role/aws-reserved/sso.amazonaws.com/{ROLE_ID}", region=""),
        ),
        replace(IAM_ROLE, resource_id="other-role"),
        replace(S3_BUCKET, region=None),
        replace(
            S3_BUCKET,
            resource_id="directory--usw2-az1--x-s3",
            arn="arn:aws:s3:::directory--usw2-az1--x-s3",
        ),
        replace(
            S3_BUCKET, resource_id="example-s3alias", arn="arn:aws:s3:::example-s3alias"
        ),
        _resource("EC2::Snapshot", SNAPSHOT_ID, _arn("ec2", f"snapshot/{SNAPSHOT_ID}")),
        _resource("EC2::Volume", "vol-wrong", _arn("ec2", "volume/vol-wrong")),
        _resource("Events::EventBus", "default", _arn("events", "event-bus/default")),
        _resource(
            "Events::Rule", "other/test-rule", _arn("events", "rule/real/test-rule")
        ),
        _resource(
            "Logs::LogGroup",
            "/aws/lambda/hello",
            _arn("logs", "log-group:/aws/lambda/hello:log-stream:test"),
        ),
        _resource(
            "CloudFormation::Stack",
            "example",
            _arn("cloudformation", "stack/example/id"),
        ),
    ],
)
def test_deletion_rejects_untrusted_or_unsupported_inventory(resource):
    assert deletion_action(resource, "aws") is None


@pytest.mark.parametrize(
    "url",
    [
        QUEUE_URL.replace("https:", "http:"),
        QUEUE_URL.replace("amazonaws.com", "amazonaws.com.invalid"),
        QUEUE_URL.replace("amazonaws.com", "amazonaws.com@untrusted.example"),
        QUEUE_URL.replace("amazonaws.com", "amazonaws.com:443"),
        QUEUE_URL.replace(REGION, "us-west-2"),
        QUEUE_URL.replace(ACCOUNT, "111122223333"),
        QUEUE_URL.replace("work.fifo", "other.fifo"),
        QUEUE_URL.replace("work.fifo", "work%2Efifo"),
        QUEUE_URL + "?query=something",
        QUEUE_URL + "#fragment",
        QUEUE_URL + "/",
    ],
)
def test_sqs_delete_requires_a_trusted_url_for_the_exact_regional_queue(url):
    assert deletion_action(replace(SQS_QUEUE, resource_id=url), "aws") is None


@pytest.mark.parametrize(
    ("partition", "region", "host"),
    [
        ("aws", "us-east-1", "queue.amazonaws.com"),
        ("aws", "us-east-1", "sqs.us-east-1.api.aws"),
        ("aws-us-gov", "us-gov-west-1", "sqs.us-gov-west-1.amazonaws.com"),
        ("aws-cn", "cn-north-1", "sqs.cn-north-1.amazonaws.com.cn"),
    ],
)
def test_sqs_delete_matches_aws_partition_and_regional_endpoint(
    partition, region, host
):
    resource = _resource(
        "SQS::Queue",
        f"https://{host}/{ACCOUNT}/queue",
        _arn("sqs", "queue", region=region, partition=partition),
        region=region,
    )
    assert deletion_action(resource, partition) is not None
    mismatched_region = replace(
        resource, region="cn-north-1", arn=_arn("sqs", "queue", region="cn-north-1")
    )
    assert deletion_action(mismatched_region, "aws") is None


@pytest.mark.parametrize(
    ("fields", "error_message"),
    [
        ({"TableArn": _arn("dynamodb", "table/other")}, "unexpected table ARN"),
        ({"DeletionProtectionEnabled": True}, "deletion protection is enabled"),
        ({"GlobalTableVersion": "2019.11.21"}, "limited to single-Region"),
        ({"Replicas": [{"RegionName": "us-east-2"}]}, "limited to single-Region"),
    ],
)
def test_dynamo_write_is_refused_when_describe_table_fails_checks(
    boto_session, fields, error_message
):
    action = deletion_action(DYNAMO_TABLE, "aws")
    assert action is not None
    aws = boto_session.client("dynamodb", region_name=REGION)
    with Stubber(aws) as stub:
        stub.add_response(
            "describe_table",
            {"Table": {"TableArn": DYNAMO_ARN, **fields}},
            {"TableName": DYNAMO_ARN},
        )
        with pytest.raises(DeletionBlocked, match=error_message):
            action.execute(_session_for(aws, "dynamodb"))
        stub.assert_no_pending_responses()


def test_legacy_dynamo_global_table_write_is_refused(boto_session):
    action = deletion_action(DYNAMO_TABLE, "aws")
    assert action is not None
    aws = boto_session.client("dynamodb", region_name=REGION)
    with Stubber(aws) as stub:
        stub.add_response(
            "describe_table",
            {"Table": {"TableArn": DYNAMO_ARN}},
            {"TableName": DYNAMO_ARN},
        )
        stub.add_response(
            "describe_global_table",
            {"GlobalTableDescription": {"GlobalTableName": "example"}},
            {"GlobalTableName": "example"},
        )
        with pytest.raises(DeletionBlocked, match="limited to single-Region"):
            action.execute(_session_for(aws, "dynamodb"))
        stub.assert_no_pending_responses()


def test_aws_dependency_error_is_returned_without_cleanup_or_retry(boto_session):
    action = deletion_action(REPOSITORY, "aws")
    assert action is not None
    aws = boto_session.client("ecr", region_name=REGION)
    with Stubber(aws) as stub:
        stub.add_client_error(
            "delete_repository",
            service_error_code="RepositoryNotEmptyException",
            expected_params={
                "registryId": ACCOUNT,
                "repositoryName": "app/worker__example",
                "force": False,
            },
        )
        with pytest.raises(ClientError) as error:
            action.execute(_session_for(aws, "ecr"))
        assert error.value.response["Error"]["Code"] == "RepositoryNotEmptyException"
        stub.assert_no_pending_responses()
