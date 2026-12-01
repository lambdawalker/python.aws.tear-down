"""Discover tagged infrastructure through the Resource Groups Tagging API."""

from collections.abc import Iterator

from ._scan import ClientSession, Job, client, pages
from .models import Resource, ScanIssue

SOURCE = "tagging"


def _collect(
    session: ClientSession, region: str, account_id: str
) -> Iterator[Resource | ScanIssue]:
    api = client(session, "resourcegroupstaggingapi", region)
    for page in pages(api, "get_resources"):
        for item in page.get("ResourceTagMappingList", []):
            arn = item.get("ResourceARN", "")
            parts = arn.split(":", 5)
            if len(parts) != 6 or parts[0] != "arn" or not parts[2] or not parts[5]:
                yield ScanIssue(
                    SOURCE,
                    region,
                    "GetResources",
                    "InvalidArn",
                    "The Tagging API returned a resource without a valid ARN.",
                )
                continue
            _, _, service, arn_region, _, path = parts
            if service == "s3" and not arn_region:
                resource_type = "s3:bucket" if "/" not in path else "s3:object"
                resource_region = region
            else:
                kind = path.replace(":", "/", 1).partition("/")
                resource_type = f"{service}:{kind[0] if kind[1] else 'resource'}"
                resource_region = arn_region or None
                if service == "wafv2" and path.startswith("global/"):
                    resource_region = None
            yield Resource(
                account_id=account_id,
                resource_type=resource_type,
                resource_id=path,
                region=resource_region,
                arn=arn,
                sources=(SOURCE,),
            )


def jobs(regions: tuple[str, ...], account_id: str) -> Iterator[Job]:
    for region in regions:
        yield Job(
            SOURCE,
            region,
            "GetResources",
            lambda session, region=region: _collect(session, region, account_id),
        )
