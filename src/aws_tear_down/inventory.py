"""Orchestrate AWS account inventory from independent read-only sources."""

import re
from collections import defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import boto3

from . import _cloud_control, _config, _explorer, _native, _tagging
from ._scan import (
    AWS_ERRORS,
    GLOBAL_RESOURCE_TYPES,
    ClientPool,
    Job,
    aws_issue,
    client,
    pages,
)
from .models import InventoryResult, Resource, ScanCoverage, ScanIssue

_DEFAULT_SOURCES = ("native", "resource-explorer", "tagging")
_SOURCE_PRIORITY = ("native", "config", "resource-explorer", "cloud-control", "tagging")
_ACCOUNT_ID = re.compile(r"[0-9]{12}")
_REGION = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+-[0-9]+")
_CFN_TYPE = re.compile(r"AWS::[A-Za-z0-9]{2,64}::[A-Za-z0-9]{2,64}")


class InventoryError(RuntimeError):
    """The account or the regional scope could not be established."""


def _discover_regions(pool: ClientPool, home_region: str) -> tuple[str, ...]:
    failures = []
    try:
        api = client(pool, "ec2", home_region)
        records = api.describe_regions(AllRegions=False).get("Regions", [])
        regions = {record["RegionName"] for record in records}
        if regions:
            return tuple(sorted(regions))
        failures.append("EC2 DescribeRegions returned no enabled regions")
    except AWS_ERRORS as error:
        issue = aws_issue("account", home_region, "DescribeRegions", error)
        failures.append(f"EC2 DescribeRegions: {issue.code}")

    try:
        api = client(pool, "account", home_region)
        responses = pages(
            api,
            "list_regions",
            RegionOptStatusContains=["ENABLED", "ENABLED_BY_DEFAULT"],
        )
        regions = {
            record["RegionName"]
            for page in responses
            for record in page.get("Regions", [])
        }
        if regions:
            return tuple(sorted(regions))
        failures.append("Account Management ListRegions returned no enabled regions")
    except AWS_ERRORS as error:
        issue = aws_issue("account", home_region, "ListRegions", error)
        failures.append(f"Account Management ListRegions: {issue.code}")

    raise InventoryError(
        "Could not discover enabled AWS regions. Pass regions explicitly or grant "
        "ec2:DescribeRegions or account:ListRegions. " + ". ".join(failures)
    )


def _run_job(
    job: Job,
    pool: ClientPool,
    account_id: str,
    partition: str,
    regions: frozenset[str],
) -> tuple[list[Resource], list[ScanIssue], ScanCoverage]:
    resources: list[Resource] = []
    issues: list[ScanIssue] = []
    failed = False
    try:
        for item in job.collect(pool):
            if isinstance(item, ScanIssue):
                issues.append(item)
            elif (
                resource := _in_scope(item, account_id, partition, regions)
            ) is not None:
                resources.append(resource)
    except AWS_ERRORS as error:
        failed = True
        issues.append(aws_issue(job.source, job.region, job.operation, error))

    status = (
        "failed" if failed and not resources else "partial" if issues else "succeeded"
    )
    return (
        resources,
        issues,
        ScanCoverage(job.source, job.region, job.operation, status, len(resources)),
    )


def _in_scope(
    resource: Resource, account_id: str, partition: str, regions: frozenset[str]
) -> Resource | None:
    if resource.account_id != account_id:
        return None
    if resource.arn:
        parts = resource.arn.split(":", 5)
        if len(parts) != 6 or parts[0] != "arn" or not parts[2] or not parts[5]:
            return None
        _, arn_partition, service, arn_region, arn_account, path = parts
        if arn_partition != partition or arn_account not in ("", account_id):
            return None

        region = resource.region
        if resource.resource_type in GLOBAL_RESOURCE_TYPES or (
            service == "wafv2" and path.startswith("global/")
        ):
            region = None
        elif region is not None and _REGION.fullmatch(arn_region):
            region = arn_region
        arn = resource.arn
        if (
            service == "logs"
            and path.startswith("log-group:")
            and ":log-stream:" not in path
        ):
            arn = arn.removesuffix(":*")
        if region != resource.region or arn != resource.arn:
            resource = replace(resource, region=region, arn=arn)
    if resource.region is not None and resource.region not in regions:
        return None
    return resource


def _priority(resource: Resource) -> int:
    return min(_SOURCE_PRIORITY.index(name) for name in resource.sources)


def _combine(left: Resource, right: Resource) -> Resource:
    preferred, other = sorted((left, right), key=_priority)
    return replace(
        preferred,
        name=preferred.name or other.name,
        arn=preferred.arn or other.arn,
        region=preferred.region or other.region,
        sources=tuple(sorted(set(left.sources) | set(right.sources))),
        created_at=preferred.created_at or other.created_at,
    )


def _identity(resource: Resource) -> tuple[str, str, str | None]:
    return resource.resource_type, resource.resource_id, resource.region


def _deduplicate(resources: Iterable[Resource]) -> tuple[Resource, ...]:
    by_arn: dict[str, Resource] = {}
    without_arn: dict[tuple[str, str, str | None], Resource] = {}
    identities: dict[tuple[str, str, str | None], set[str]] = defaultdict(set)
    for resource in resources:
        key = _identity(resource)
        if resource.arn:
            arn = resource.arn
            identities[key].add(arn)
            by_arn[arn] = _combine(by_arn[arn], resource) if arn in by_arn else resource
        else:
            without_arn[key] = (
                _combine(without_arn[key], resource) if key in without_arn else resource
            )

    for key, resource in list(without_arn.items()):
        if len(identities[key]) == 1:
            arn = next(iter(identities[key]))
            by_arn[arn] = _combine(by_arn[arn], resource)
            del without_arn[key]

    return tuple(
        sorted(
            (*by_arn.values(), *without_arn.values()),
            key=lambda row: (
                row.region or "",
                row.resource_type,
                row.resource_id,
                row.arn or "",
            ),
        )
    )


def list_resources(
    *,
    profile_name: str | None = None,
    session: boto3.Session | None = None,
    home_region: str | None = None,
    regions: Iterable[str] | None = None,
    expected_account_id: str | None = None,
    sources: Iterable[str] = _DEFAULT_SOURCES,
    explorer_view_arn: str | None = None,
    cloud_control_types: Iterable[str] = (),
    max_workers: int = 16,
) -> InventoryResult:
    """Inventory the authenticated account across enabled or explicitly selected regions.

    AWS API failures during collection are returned with any resources found.
    Raises InventoryError if the account identity or region scope is unknown.
    """
    if profile_name is not None and session is not None:
        raise ValueError("Pass either profile_name or session.")
    if max_workers < 1:
        raise ValueError("max_workers must be at least 1.")
    if expected_account_id is not None and not _ACCOUNT_ID.fullmatch(
        expected_account_id
    ):
        raise ValueError("expected_account_id must be a 12-digit AWS account ID.")

    selected_sources = set(sources)
    unknown_sources = selected_sources - set(_SOURCE_PRIORITY)
    if unknown_sources:
        raise ValueError(
            f"Unknown inventory sources: {', '.join(sorted(unknown_sources))}"
        )
    selected_types = tuple(sorted(set(cloud_control_types)))
    if any(not _CFN_TYPE.fullmatch(value) for value in selected_types):
        raise ValueError(
            "Cloud Control types must have the form AWS::Service::Resource."
        )
    if selected_types:
        selected_sources.add("cloud-control")
    elif "cloud-control" in selected_sources:
        raise ValueError("Pass cloud_control_types to use Cloud Control.")
    if not selected_sources:
        raise ValueError("At least one inventory source is required.")
    if explorer_view_arn is not None and "resource-explorer" not in selected_sources:
        raise ValueError("explorer_view_arn requires the resource-explorer source.")

    selected_regions = tuple(sorted(set(regions))) if regions is not None else None
    if selected_regions is not None and (
        not selected_regions
        or any(not _REGION.fullmatch(region) for region in selected_regions)
    ):
        raise ValueError("regions must contain one or more valid AWS region names.")
    if home_region is not None and not _REGION.fullmatch(home_region):
        raise ValueError("home_region must be a valid AWS region name.")

    try:
        if session is None:
            session = boto3.Session(profile_name=profile_name)
        home = (
            home_region
            or session.region_name
            or (selected_regions[0] if selected_regions else "us-east-1")
        )
        pool = ClientPool(session)
        identity = client(pool, "sts", home).get_caller_identity()
    except AWS_ERRORS as error:
        issue = aws_issue("account", home_region, "GetCallerIdentity", error)
        raise InventoryError(
            f"Could not verify AWS account identity ({issue.code})."
        ) from error
    account_id = identity["Account"]
    partition = identity["Arn"].split(":", 2)[1]
    if expected_account_id is not None and account_id != expected_account_id:
        raise InventoryError(
            f"AWS credentials resolve to account {account_id}, expected {expected_account_id}."
        )
    if selected_regions is None:
        selected_regions = _discover_regions(pool, home)
    for region in selected_regions:
        if session.get_partition_for_region(region) != partition:
            raise ValueError(
                f"AWS region {region} is outside the {partition} partition."
            )

    jobs = []
    if "native" in selected_sources:
        jobs.extend(_native.jobs(selected_regions, home, account_id, partition))
    if "resource-explorer" in selected_sources:
        jobs.extend(
            _explorer.jobs(
                selected_regions, home, account_id, partition, explorer_view_arn
            )
        )
    if "tagging" in selected_sources:
        jobs.extend(_tagging.jobs(selected_regions, account_id))
    if "config" in selected_sources:
        jobs.extend(_config.jobs(selected_regions, account_id, partition))
    if "cloud-control" in selected_sources:
        jobs.extend(
            _cloud_control.jobs(selected_regions, home, account_id, selected_types)
        )

    scope = frozenset(selected_regions)
    resources: list[Resource] = []
    issues: list[ScanIssue] = []
    coverage: list[ScanCoverage] = []
    with ThreadPoolExecutor(max_workers=max_workers) as workers:
        reports = workers.map(
            lambda job: _run_job(job, pool, account_id, partition, scope), jobs
        )
        for found, problems, report in reports:
            resources.extend(found)
            issues.extend(problems)
            coverage.append(report)
    return InventoryResult(
        account_id,
        partition,
        selected_regions,
        _deduplicate(resources),
        tuple(issues),
        tuple(coverage),
    )
