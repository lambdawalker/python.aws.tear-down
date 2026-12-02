"""Native delete operations for individual, verified inventory records."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache, lru_cache
from types import MappingProxyType

from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import UnknownRegionError
from botocore.regions import EndpointResolver
from botocore.session import get_session

from ._scan import CLIENT_CONFIG, ClientSession
from .models import Resource

_DELETE_CONFIG = CLIENT_CONFIG.merge(
    Config(
        retries={"mode": "standard", "total_max_attempts": 1},
        ignore_configured_endpoint_urls=True,
    )
)
_ACCOUNT = re.compile(r"[0-9]{12}")
_REGION = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+-[0-9]+")
_EVENT_BUS = r"[.\-_A-Za-z0-9/]{1,256}"
_EVENT_RULE = r"[.\-_A-Za-z0-9]{1,64}"
_ECR_COMPONENT = r"[a-z0-9]+(?:(?:\.|__?|-+)[a-z0-9]+)*"
_IAM_ROLE_PATH = re.compile(r"[A-Za-z0-9+=,.@_/-]{0,510}")


class DeletionBlocked(RuntimeError):
    """A read-only check prevented sending the delete request."""


@dataclass(frozen=True)
class DeleteAction:
    confirmation: str
    effect: str
    region: str | None
    permission_targets: tuple[tuple[str, str], ...]
    _service: str
    _operation: str
    _parameters: Mapping[str, str | bool]

    def execute(self, session: ClientSession, *, home_region: str | None = None) -> None:
        """Submit one native deletion using the already verified session."""
        api = session.client(
            self._service, region_name=self.region or home_region, config=_DELETE_CONFIG
        )
        if self._operation == "delete_table":
            _check_dynamo_table(
                api, str(self._parameters["TableName"]), self.confirmation
            )
        getattr(api, self._operation)(**self._parameters)


@dataclass(frozen=True)
class _Spec:
    service: str
    operation: str
    parameter: str
    path_prefix: str
    identifier_pattern: str
    effect: str
    use_arn: bool = False


_OPERATIONS = {
    "AWS::S3::Bucket": _Spec(
        "s3",
        "delete_bucket",
        "Bucket",
        "",
        r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]",
        "Permanently deletes the bucket. AWS requires all objects, versions, and delete markers to be removed first.",
    ),
    "AWS::Lambda::Function": _Spec(
        "lambda",
        "delete_function",
        "FunctionName",
        "function:",
        r"[A-Za-z0-9_-]{1,64}",
        "Permanently deletes the function and all of its versions and aliases.",
        use_arn=True,
    ),
    "AWS::DynamoDB::Table": _Spec(
        "dynamodb",
        "delete_table",
        "TableName",
        "table/",
        r"[A-Za-z0-9_.-]{3,255}",
        "Permanently deletes a single-Region table and all of its items and indexes. Deletion completes asynchronously.",
        use_arn=True,
    ),
    "AWS::EC2::Volume": _Spec(
        "ec2",
        "delete_volume",
        "VolumeId",
        "volume/",
        r"vol-(?:[a-f0-9]{8}|[a-f0-9]{17})",
        "Permanently deletes the detached volume and its data. Deletion can take several minutes.",
    ),
    "AWS::EC2::Snapshot": _Spec(
        "ec2",
        "delete_snapshot",
        "SnapshotId",
        "snapshot/",
        r"snap-(?:[a-f0-9]{8}|[a-f0-9]{17})",
        "Deletes this restore point. AWS can retain it in Recycle Bin when a retention rule applies.",
    ),
    "AWS::EC2::SecurityGroup": _Spec(
        "ec2",
        "delete_security_group",
        "GroupId",
        "security-group/",
        r"sg-(?:[a-f0-9]{8}|[a-f0-9]{17})",
        "Permanently deletes the security group and its rules. AWS enforces dependency restrictions.",
    ),
    "AWS::SQS::Queue": _Spec(
        "sqs",
        "delete_queue",
        "QueueUrl",
        "",
        r"(?=.{1,80}\Z)[A-Za-z0-9_-]+(?:\.fifo)?",
        "Permanently deletes the queue and its messages. Deletion can take up to 60 seconds.",
    ),
    "AWS::SNS::Topic": _Spec(
        "sns",
        "delete_topic",
        "TopicArn",
        "",
        r"(?=.{1,256}\Z)[A-Za-z0-9_-]+(?:\.fifo)?",
        "Permanently deletes the topic and its subscriptions. Pending notifications may go undelivered.",
        use_arn=True,
    ),
    "AWS::ECR::Repository": _Spec(
        "ecr",
        "delete_repository",
        "repositoryName",
        "repository/",
        rf"(?=.{{2,256}}\Z){_ECR_COMPONENT}(?:/{_ECR_COMPONENT})*",
        "Permanently deletes the repository. AWS requires it to be empty.",
    ),
    "AWS::Logs::LogGroup": _Spec(
        "logs",
        "delete_log_group",
        "logGroupName",
        "log-group:",
        r"[.\-_/\#A-Za-z0-9]{1,512}",
        "Permanently deletes the log group, its log streams, and all stored events.",
    ),
    "AWS::Events::EventBus": _Spec(
        "events",
        "delete_event_bus",
        "Name",
        "event-bus/",
        _EVENT_BUS,
        "Permanently deletes the custom or partner event bus. AWS requires its rules to be removed first.",
    ),
    "AWS::Events::Rule": _Spec(
        "events",
        "delete_rule",
        "Name",
        "rule/",
        rf"(?:{_EVENT_BUS}/)?{_EVENT_RULE}",
        "Permanently deletes the rule once its targets have been removed. Events may still match briefly.",
    ),
    "AWS::CertificateManager::Certificate": _Spec(
        "acm",
        "delete_certificate",
        "CertificateArn",
        "certificate/",
        r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
        "Permanently deletes the certificate and its associated private key in ACM. AWS rejects deletion while it is in use.",
        use_arn=True,
    ),
    "AWS::IAM::Role": _Spec(
        "iam",
        "delete_role",
        "RoleName",
        "role/",
        r"[A-Za-z0-9_+=,.@-]{1,64}",
        "Permanently deletes the IAM role. Remove inline policies, managed policy attachments, and instance profile associations first.",
    ),
}


@cache
def _endpoint_resolver() -> EndpointResolver:
    return EndpointResolver(get_session().get_data("endpoints"))


@lru_cache(maxsize=64)
def _region_partition(region: str) -> str | None:
    if not _REGION.fullmatch(region):
        return None
    try:
        return _endpoint_resolver().get_partition_for_region(region)
    except UnknownRegionError:
        return None


@lru_cache(maxsize=64)
def _sqs_hosts(region: str) -> frozenset[str]:
    endpoint = _endpoint_resolver().construct_endpoint("sqs", region) or {}
    hosts = [endpoint.get("hostname"), endpoint.get("sslCommonName")]
    hosts.extend(variant.get("hostname") for variant in endpoint.get("variants", ()))
    return frozenset(host for host in hosts if host and "{" not in host)


def _bucket_name_valid(name: str) -> bool:
    return (
        ".." not in name
        and not re.fullmatch(r"(?:[0-9]+\.){3}[0-9]+", name)
        and not name.endswith(("-s3alias", "--ol-s3", ".mrap", "--x-s3", "--table-s3"))
    )


def _check_dynamo_table(api: BaseClient, arn: str, name: str) -> None:
    table = api.describe_table(TableName=arn).get("Table", {})
    if table.get("TableArn") != arn:
        raise DeletionBlocked("DynamoDB returned an unexpected table ARN.")
    if table.get("DeletionProtectionEnabled"):
        raise DeletionBlocked("DynamoDB deletion protection is enabled for this table.")
    global_table_message = "This action is limited to single-Region DynamoDB tables."
    if any(
        table.get(key)
        for key in ("GlobalTableVersion", "Replicas", "GlobalTableWitnesses")
    ):
        raise DeletionBlocked(global_table_message)
    # Legacy global tables use separate discovery APIs from regional tables.
    try:
        api.describe_global_table(GlobalTableName=name)
    except api.exceptions.GlobalTableNotFoundException:
        return
    raise DeletionBlocked(global_table_message)


def deletion_action(resource: Resource, partition: str) -> DeleteAction | None:
    """Translate a native inventory row only when its ARN and identifier agree."""
    spec = _OPERATIONS.get(resource.resource_type)
    region, arn, account = resource.region, resource.arn, resource.account_id
    if (
        spec is None
        or "native" not in resource.sources
        or not arn
        or not _ACCOUNT.fullmatch(account)
    ):
        return None
    if spec.service == "iam":
        if (
            region is not None
            or partition not in _endpoint_resolver().get_available_partitions()
        ):
            return None
    elif not region or _region_partition(region) != partition:
        return None

    identifier = resource.resource_id
    if spec.service == "sqs":
        identifier = arn.rsplit(":", 1)[-1]
    if not re.fullmatch(spec.identifier_pattern, identifier):
        return None

    arn_region, arn_account = region or "", account
    if spec.service == "s3":
        if not _bucket_name_valid(identifier):
            return None
        arn_region = arn_account = ""
    elif spec.operation == "delete_snapshot":
        # EC2 snapshot ARNs omit the account; the native list uses OwnerIds=self.
        arn_account = ""
    arn_prefix = f"arn:{partition}:{spec.service}:{arn_region}:{arn_account}:"
    if spec.service == "iam":
        role_prefix = f"{arn_prefix}{spec.path_prefix}"
        if not arn.startswith(role_prefix):
            return None
        path, _, name = arn.removeprefix(role_prefix).rpartition("/")
        if (
            name != identifier
            or not _IAM_ROLE_PATH.fullmatch(path)
            or path.partition("/")[0] in {"aws-service-role", "aws-reserved"}
        ):
            return None
    elif arn != f"{arn_prefix}{spec.path_prefix}{identifier}":
        return None

    parameters: dict[str, str | bool] = {
        spec.parameter: arn if spec.use_arn else identifier
    }
    if spec.service == "s3":
        parameters["ExpectedBucketOwner"] = account
    elif spec.service == "sqs":
        queue_url = resource.resource_id
        if all(
            queue_url != f"https://{host}/{account}/{identifier}"
            for host in _sqs_hosts(region)
        ):
            return None
        parameters["QueueUrl"] = queue_url
    elif spec.service == "ecr":
        parameters.update(registryId=account, force=False)
    elif spec.operation == "delete_event_bus" and identifier == "default":
        return None
    elif spec.operation == "delete_rule":
        bus, _, name = identifier.rpartition("/")
        parameters.update(
            Name=name, EventBusName=f"{arn_prefix}event-bus/{bus or 'default'}"
        )

    api_action = spec.operation.title().replace("_", "")
    permission_targets = ((f"{spec.service}:{api_action}", arn),)
    if spec.operation == "delete_table":
        permission_targets += (
            ("dynamodb:DescribeTable", arn),
            (
                "dynamodb:DescribeGlobalTable",
                f"arn:{partition}:dynamodb::{account}:global-table/{identifier}",
            ),
        )

    return DeleteAction(
        confirmation=identifier,
        effect=spec.effect,
        region=region,
        permission_targets=permission_targets,
        _service=spec.service,
        _operation=spec.operation,
        _parameters=MappingProxyType(parameters),
    )
