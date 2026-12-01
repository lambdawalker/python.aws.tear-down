"""Inventory using existing AWS Resource Explorer indexes and views."""

import re
from collections.abc import Iterator
from functools import partial

from ._scan import AWS_ERRORS, ClientSession, Job, aws_issue, client, pages
from .models import Resource, ScanIssue

_SOURCE = "resource-explorer"
_SERVICE = "resource-explorer-2"
_REGION = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+-[0-9]+")


def jobs(
    regions: tuple[str, ...],
    home_region: str,
    account_id: str,
    partition: str,
    view_arn: str | None,
) -> Iterator[Job]:
    if view_arn is not None:
        parts = _view_parts(view_arn, partition)
        if parts is None:
            issue = ScanIssue(
                _SOURCE,
                None,
                "GetView",
                "InvalidViewArn",
                f"Expected a Resource Explorer view ARN in partition {partition}.",
            )
            yield Job(_SOURCE, None, "GetView", lambda session: (issue,))
            return
        region, _ = parts
        yield _job(region, regions, account_id, partition, view_arn)
        return

    for region in regions:
        yield _job(region, regions, account_id, partition)

    global_region = "us-east-1" if partition == "aws" else home_region
    if global_region not in regions:
        yield _job(global_region, regions, account_id, partition)


def _job(
    region: str,
    resource_regions: tuple[str, ...],
    account_id: str,
    partition: str,
    view_arn: str | None = None,
) -> Job:
    return Job(
        _SOURCE,
        region,
        "ListResources",
        partial(
            _scan_region,
            region=region,
            resource_regions=resource_regions,
            account_id=account_id,
            partition=partition,
            view_arn=view_arn,
        ),
    )


def _view_parts(arn: str, partition: str) -> tuple[str, str] | None:
    parts = arn.split(":", 5)
    if len(parts) != 6 or parts[:3] != ["arn", partition, _SERVICE]:
        return None
    region, owner, resource = parts[3:]
    if (
        not _REGION.fullmatch(region)
        or not re.fullmatch(r"[0-9]{12}", owner)
        or not resource.startswith("view/")
        or not resource.removeprefix("view/")
    ):
        return None
    return region, owner


def _scan_region(
    session: ClientSession,
    *,
    region: str,
    resource_regions: tuple[str, ...],
    account_id: str,
    partition: str,
    view_arn: str | None,
) -> Iterator[Resource | ScanIssue]:
    explicit_view = view_arn is not None
    operation = "GetView" if explicit_view else "ListIndexes"
    try:
        if explicit_view and session.get_partition_for_region(region) != partition:
            yield ScanIssue(
                _SOURCE,
                region,
                operation,
                "InvalidViewArn",
                f"The view's Region {region} is outside partition {partition}.",
            )
            return

        explorer = client(session, _SERVICE, region)

        # First search in an unconfigured Region can create an index and view.
        operation = "ListIndexes"
        indexed = any(
            index.get("Region") == region
            for page in pages(explorer, "list_indexes", Regions=[region])
            for index in page.get("Indexes") or ()
        )
        if not indexed:
            yield ScanIssue(
                _SOURCE,
                region,
                operation,
                "MissingIndex",
                "Resource Explorer has no existing user-owned index in this Region.",
            )
            return

        operation = "GetIndex"
        index = explorer.get_index()
        state = index.get("State")
        if state != "ACTIVE":
            yield ScanIssue(
                _SOURCE,
                region,
                operation,
                "InactiveIndex",
                f"Resource Explorer index state is {state or 'unknown'}.",
            )
            return

        if view_arn is None:
            operation = "GetDefaultView"
            view_arn = explorer.get_default_view().get("ViewArn")
            if not view_arn:
                yield ScanIssue(
                    _SOURCE,
                    region,
                    operation,
                    "MissingView",
                    "Resource Explorer has no existing default view in this Region.",
                )
                return

        operation = "GetView"
        view_parts = _view_parts(view_arn, partition)
        if view_parts is None or view_parts[0] != region:
            yield ScanIssue(
                _SOURCE,
                region,
                operation,
                "InvalidViewArn",
                "Resource Explorer returned an invalid view ARN for this Region.",
            )
            return

        view = explorer.get_view(ViewArn=view_arn).get("View")
        if view is None or view.get("ViewArn", view_arn) != view_arn:
            yield ScanIssue(
                _SOURCE,
                region,
                operation,
                "UnverifiedView",
                "Resource Explorer did not return the requested view metadata.",
            )
            return
        filter_string = (view.get("Filters") or {}).get("FilterString") or ""
        if filter_string.strip():
            yield ScanIssue(
                _SOURCE,
                region,
                operation,
                "FilteredView",
                "The Resource Explorer view filters its inventory.",
            )

        if view_parts[1] == account_id:
            covered_regions = {region, *(index.get("ReplicatingFrom") or ())}
            if explicit_view:
                for missing_region in sorted(set(resource_regions) - covered_regions):
                    yield ScanIssue(
                        _SOURCE,
                        missing_region,
                        "GetIndex",
                        "RegionOutsideView",
                        f"The index in {region} does not receive results from this Region.",
                    )
            else:
                resource_regions = tuple(
                    requested
                    for requested in resource_regions
                    if requested in covered_regions
                )
        else:
            yield ScanIssue(
                _SOURCE,
                region,
                "GetIndex",
                "UnverifiedViewCoverage",
                "The shared view uses an index owned by another account.",
            )

        operation = "ListResources"
        malformed = 0
        region_filter = ",".join((*resource_regions, "global"))
        for page in pages(
            explorer,
            "list_resources",
            ViewArn=view_arn,
            Filters={"FilterString": f"accountid:{account_id} region:{region_filter}"},
            MaxResults=100,
        ):
            for row in page.get("Resources") or ():
                owner = row.get("OwningAccountId")
                if owner and owner != account_id:
                    continue
                arn = row.get("Arn") or ""
                arn_parts = arn.split(":", 5)
                resource_type = row.get("CfnResourceType") or row.get("ResourceType")
                if (
                    not owner
                    or not resource_type
                    or len(arn_parts) != 6
                    or arn_parts[0] != "arn"
                ):
                    malformed += 1
                    continue
                if arn_parts[1] != partition:
                    continue
                resource_region = row.get("Region") or arn_parts[3] or None
                if resource_region == "global":
                    resource_region = None
                if (
                    resource_region is not None
                    and resource_region not in resource_regions
                ):
                    continue
                yield Resource(
                    account_id=account_id,
                    resource_type=resource_type,
                    resource_id=arn,
                    region=resource_region,
                    arn=arn,
                    name=_name_tag(row),
                    sources=(_SOURCE,),
                )
        if malformed:
            yield ScanIssue(
                _SOURCE,
                region,
                operation,
                "IncompleteResourceRecords",
                f"Resource Explorer omitted identity fields for {malformed} resource records.",
            )
    except AWS_ERRORS as error:
        yield aws_issue(_SOURCE, region, operation, error)


def _name_tag(row: dict) -> str | None:
    for prop in row.get("Properties") or ():
        tags = prop.get("Data")
        if prop.get("Name") != "tags" or not isinstance(tags, list):
            continue
        for tag in tags:
            if isinstance(tag, dict) and tag.get("Key") == "Name":
                value = tag.get("Value")
                if isinstance(value, str) and value:
                    return value
    return None
