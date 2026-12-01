"""List caller-selected Cloud Control resource types using standard AWS credentials."""

from collections.abc import Iterator

from ._scan import GLOBAL_RESOURCE_TYPES, ClientSession, Job, client, pages
from .models import Resource, ScanIssue

SOURCE = "cloud-control"


def _collect(
    session: ClientSession, region: str, account_id: str, resource_type: str
) -> Iterator[Resource | ScanIssue]:
    api = client(session, "cloudcontrol", region)
    for page in pages(api, "list_resources", TypeName=resource_type):
        for description in page.get("ResourceDescriptions", []):
            identifier = description.get("Identifier")
            if not identifier:
                yield ScanIssue(
                    SOURCE,
                    region,
                    f"ListResources({resource_type})",
                    "MissingIdentifier",
                    "Cloud Control returned an empty resource identifier.",
                )
                continue
            arn_parts = identifier.split(":", 5)
            arn = (
                identifier
                if len(arn_parts) == 6
                and arn_parts[0] == "arn"
                and "|" not in identifier
                else None
            )
            yield Resource(
                account_id=account_id,
                resource_type=resource_type,
                resource_id=identifier,
                region=None if resource_type in GLOBAL_RESOURCE_TYPES else region,
                arn=arn,
                sources=(SOURCE,),
            )


def jobs(
    regions: tuple[str, ...], home_region: str, account_id: str, types: tuple[str, ...]
) -> Iterator[Job]:
    for resource_type in types:
        global_type = resource_type in GLOBAL_RESOURCE_TYPES
        for region in (home_region,) if global_type else regions:
            yield Job(
                SOURCE,
                None if global_type else region,
                f"ListResources({resource_type})",
                lambda session, region=region, resource_type=resource_type: _collect(
                    session, region, account_id, resource_type
                ),
            )
