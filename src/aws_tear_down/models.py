"""Public result types returned by the inventory scanner."""

from dataclasses import asdict, dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class Resource:
    """Identity metadata for one resource owned by the scanned account."""

    account_id: str
    resource_type: str
    resource_id: str
    region: str | None = None
    arn: str | None = None
    name: str | None = None
    sources: tuple[str, ...] = ()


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
