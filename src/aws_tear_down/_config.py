"""Discover recorded resource identities from regional AWS Config queries."""

from __future__ import annotations

import json
from collections.abc import Iterator
from functools import partial

from ._scan import GLOBAL_RESOURCE_TYPES, ClientSession, Job, client, pages
from .models import Resource, ScanIssue, _format_creation_time

_SOURCE = "config"
_QUERY = (
    "SELECT resourceType, resourceId, resourceName, arn, accountId, awsRegion, "
    "resourceCreationTime"
)
_SELECT = "SelectResourceConfig"
_STATUS = "DescribeConfigurationRecorderStatus"
_RECORDERS = "DescribeConfigurationRecorders"
_GLOBAL_REGIONS = {"global", "aws-global"}


def jobs(regions: tuple[str, ...], account_id: str, partition: str) -> Iterator[Job]:
    for region in regions:
        yield Job(
            _SOURCE,
            region,
            _SELECT,
            partial(_select, region=region, account_id=account_id, partition=partition),
        )
        yield Job(_SOURCE, region, _STATUS, partial(_recorder_status, region=region))
        yield Job(_SOURCE, region, _RECORDERS, partial(_recorder_scope, region=region))


def _select(
    session: ClientSession, *, region: str, account_id: str, partition: str
) -> Iterator[Resource | ScanIssue]:
    config = client(session, "config", region)
    for page in pages(config, "select_resource_config", Expression=_QUERY):
        for raw in page.get("Results", ()):
            yield _resource(raw, region, account_id, partition)


def _resource(
    raw: str, region: str, account_id: str, partition: str
) -> Resource | ScanIssue:
    try:
        item = json.loads(raw)
    except json.JSONDecodeError:
        item = None
    if not isinstance(item, dict) or not all(
        isinstance(item.get(field), str) and item[field]
        for field in ("resourceType", "resourceId")
    ):
        return _issue(
            region,
            _SELECT,
            "InvalidConfigResult",
            "AWS Config returned an invalid resource identity.",
        )

    if item.get("accountId") != account_id:
        return _issue(
            region,
            _SELECT,
            "UnverifiedOwner",
            "An AWS Config result lacks the scanned account ID.",
        )

    arn = item.get("arn") or None
    arn_parts = arn.split(":", 5) if isinstance(arn, str) else []
    if arn is not None:
        if (
            len(arn_parts) != 6
            or arn_parts[0] != "arn"
            or not arn_parts[2]
            or not arn_parts[5]
        ):
            return _issue(
                region,
                _SELECT,
                "InvalidConfigResult",
                "AWS Config returned an invalid resource ARN.",
            )
        if arn_parts[1] != partition or arn_parts[4] not in ("", account_id):
            return _issue(
                region,
                _SELECT,
                "UnverifiedOwner",
                "An AWS Config ARN has a different account or partition.",
            )

    resource_type = item["resourceType"]
    recorded_region = item.get("awsRegion")
    recorded_region = recorded_region if isinstance(recorded_region, str) else ""
    arn_region = arn_parts[3] if arn_parts else ""
    resource_region = arn_region or recorded_region or region
    if (
        resource_type in GLOBAL_RESOURCE_TYPES
        or recorded_region.lower() in _GLOBAL_REGIONS
        or arn_region.lower() in _GLOBAL_REGIONS
        or (
            arn_parts and arn_parts[2] == "wafv2" and arn_parts[5].startswith("global/")
        )
    ):
        resource_region = None

    name = item.get("resourceName")
    return Resource(
        account_id=account_id,
        resource_type=resource_type,
        resource_id=item["resourceId"],
        region=resource_region,
        arn=arn,
        name=name if isinstance(name, str) and name else None,
        sources=(_SOURCE,),
        created_at=_format_creation_time(item.get("resourceCreationTime")),
    )


def _recorder_status(session: ClientSession, *, region: str) -> Iterator[ScanIssue]:
    config = client(session, "config", region)
    statuses = config.describe_configuration_recorder_status().get(
        "ConfigurationRecordersStatus", ()
    )
    if not statuses:
        yield _issue(
            region,
            _STATUS,
            "RecorderMissing",
            "This Region has no customer-managed AWS Config recorder.",
        )

    for status in statuses:
        if status.get("recording") is False:
            yield _issue(
                region,
                _STATUS,
                "RecorderStopped",
                "The AWS Config recorder is stopped. Results may be stale.",
            )
        elif status.get("recording") is not True:
            yield _issue(
                region,
                _STATUS,
                "RecorderStatusUnknown",
                "AWS Config returned an unknown recording status.",
            )
        elif status.get("lastStatus", "").lower() == "failure":
            yield _issue(
                region,
                _STATUS,
                "RecorderError",
                "The latest AWS Config recording event failed.",
            )
        elif status.get("lastStatus", "").lower() == "pending":
            yield _issue(
                region,
                _STATUS,
                "RecorderPending",
                "The latest AWS Config recording event is pending.",
            )


def _recorder_scope(session: ClientSession, *, region: str) -> Iterator[ScanIssue]:
    config = client(session, "config", region)
    for recorder in config.describe_configuration_recorders().get(
        "ConfigurationRecorders", ()
    ):
        group = recorder.get("recordingGroup", {})
        strategy = group.get("recordingStrategy", {}).get("useOnly")
        if strategy == "EXCLUSION_BY_RESOURCE_TYPES" or (
            group and not group.get("allSupported")
        ):
            yield _issue(
                region,
                _RECORDERS,
                "LimitedRecordingScope",
                "AWS Config records a subset of supported types.",
            )

        mode = recorder.get("recordingMode", {})
        if mode.get("recordingFrequency") == "DAILY" or any(
            override.get("recordingFrequency") == "DAILY"
            for override in mode.get("recordingModeOverrides", ())
        ):
            yield _issue(
                region,
                _RECORDERS,
                "DailyRecording",
                "AWS Config records some changes on a daily schedule.",
            )


def _issue(region: str, operation: str, code: str, message: str) -> ScanIssue:
    return ScanIssue(
        source=_SOURCE, region=region, operation=operation, code=code, message=message
    )
