"""Public result types returned by the inventory scanner."""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from botocore.utils import parse_timestamp


@dataclass(frozen=True)
class Resource:
    """Metadata for an owned resource, with its creation timestamp in UTC when known."""

    account_id: str
    resource_type: str
    resource_id: str
    region: str | None = None
    arn: str | None = None
    name: str | None = None
    sources: tuple[str, ...] = ()
    created_at: str | None = None


def _format_creation_time(value: object, *, milliseconds: bool = False) -> str | None:
    """Normalize a timestamp supplied by an AWS service to ISO 8601 UTC."""
    try:
        if isinstance(value, str):
            value = parse_timestamp(value)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            seconds = value / 1000 if milliseconds else value
            value = datetime.fromtimestamp(seconds, tz=timezone.utc)
        if isinstance(value, datetime) and value.utcoffset() is not None:
            timestamp = value.astimezone(timezone.utc).isoformat()
            return timestamp.removesuffix("+00:00") + "Z"
    except (OSError, OverflowError, ValueError):
        pass
    return None


@dataclass(frozen=True)
class ScanIssue:
    """An AWS API failure or a known gap in source coverage."""

    source: str
    region: str | None
    operation: str
    code: str
    message: str


@dataclass(frozen=True)
class ScanCoverage:
    """Outcome of one source operation, including successful empty responses."""

    source: str
    region: str | None
    operation: str
    status: Literal["succeeded", "partial", "failed"]
    resource_count: int


@dataclass(frozen=True)
class InventoryResult:
    """Resources and scan diagnostics for one account."""

    account_id: str
    partition: str
    regions: tuple[str, ...]
    resources: tuple[Resource, ...]
    issues: tuple[ScanIssue, ...]
    coverage: tuple[ScanCoverage, ...]

    @property
    def partial(self) -> bool:
        """Whether any scan operation reported a known coverage issue."""
        return bool(self.issues)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return {**asdict(self), "partial": self.partial}
