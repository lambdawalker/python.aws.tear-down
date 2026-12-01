"""AWS client and scan helpers shared by the inventory sources."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from threading import Lock
from typing import Any, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .models import Resource, ScanIssue

AWS_ERRORS = (ClientError, BotoCoreError)
GLOBAL_RESOURCE_TYPES = {
    "AWS::CloudFront::Distribution",
    "AWS::ECR::PublicRepository",
    "AWS::GlobalAccelerator::Accelerator",
    "AWS::GlobalAccelerator::EndpointGroup",
    "AWS::GlobalAccelerator::Listener",
    "AWS::IAM::Group",
    "AWS::IAM::ManagedPolicy",
    "AWS::IAM::Policy",
    "AWS::IAM::Role",
    "AWS::IAM::User",
    "AWS::RDS::GlobalCluster",
    "AWS::Route53::HealthCheck",
    "AWS::Route53::HostedZone",
}

CLIENT_CONFIG = Config(
    retries={"mode": "standard", "total_max_attempts": 4},
    connect_timeout=5,
    read_timeout=30,
)


class ClientSession(Protocol):
    def client(self, service_name: str, **kwargs: Any) -> Any: ...

    def get_partition_for_region(self, region_name: str) -> str: ...


class ClientPool:
    """Serialize boto3 session access and share thread-safe service clients."""

    def __init__(self, session: boto3.Session) -> None:
        self._session = session
        self._lock = Lock()
        self._clients: dict[tuple[str, str | None], Any] = {}

    def client(self, service_name: str, **kwargs: Any) -> Any:
        key = (service_name, kwargs.get("region_name"))
        with self._lock:
            if key not in self._clients:
                self._clients[key] = self._session.client(service_name, **kwargs)
            return self._clients[key]

    def get_partition_for_region(self, region_name: str) -> str:
        with self._lock:
            return self._session.get_partition_for_region(region_name)


@dataclass(frozen=True)
class Job:
    source: str
    region: str | None
    operation: str
    collect: Callable[[ClientSession], Iterable[Resource | ScanIssue]]


def client(session: ClientSession, service: str, region: str) -> Any:
    return session.client(service, region_name=region, config=CLIENT_CONFIG)


def pages(aws_client: Any, operation: str, **kwargs: Any) -> Iterator[dict[str, Any]]:
    """Run all SDK paginator pages, or one request for a non-paginated API."""
    if aws_client.can_paginate(operation):
        yield from aws_client.get_paginator(operation).paginate(**kwargs)
    else:
        yield getattr(aws_client, operation)(**kwargs)


def aws_issue(
    source: str, region: str | None, operation: str, error: Exception
) -> ScanIssue:
    if isinstance(error, ClientError):
        details = error.response.get("Error", {})
        return ScanIssue(
            source,
            region,
            operation,
            details.get("Code") or "ClientError",
            details.get("Message") or str(error),
        )
    return ScanIssue(source, region, operation, type(error).__name__, str(error))
