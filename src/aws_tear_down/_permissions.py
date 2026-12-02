"""Read-only evaluation of delete permissions for the active scan."""

from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from ._delete import DeleteAction
from ._scan import AWS_ERRORS, ClientSession, client, pages

_UNAVAILABLE = (
    "Could not complete IAM policy simulation. The profile may lack "
    "iam:SimulatePrincipalPolicy or iam:GetRole."
)
_RESOURCE_BATCH_SIZE = 50


def check_delete_permissions(
    session: ClientSession,
    caller_arn: str,
    actions: Mapping[str, DeleteAction],
    *,
    home_region: str,
) -> tuple[dict[str, str], str | None]:
    """Simulate the IAM principal's policies, allowing for incomplete results."""
    if not actions:
        return {}, None

    targets = defaultdict(set)
    for action in actions.values():
        for permission, arn in action.permission_targets:
            targets[permission, action.region].add(arn)

    decisions: dict[tuple[str, str | None, str], str] = {}
    message = None
    try:
        iam = client(session, "iam", home_region)
        principal = _policy_source(iam, caller_arn)
        if principal is None:
            message = "IAM policy simulation requires a resolvable IAM user or role."
        else:
            for (permission, region), arns in targets.items():
                ordered = sorted(arns)
                for offset in range(0, len(ordered), _RESOURCE_BATCH_SIZE):
                    batch = ordered[offset : offset + _RESOURCE_BATCH_SIZE]
                    evaluated = _simulate(iam, principal, permission, region, batch)
                    for arn, decision in evaluated.items():
                        decisions[permission, region, arn] = decision
    except AWS_ERRORS:
        message = _UNAVAILABLE

    statuses = {}
    for key, action in actions.items():
        outcomes = {
            decisions.get((permission, action.region, arn), "unknown")
            for permission, arn in action.permission_targets
        }
        if "denied" in outcomes:
            statuses[key] = "denied"
        elif outcomes == {"allowed"}:
            statuses[key] = "allowed"
        else:
            statuses[key] = "unknown"
    return statuses, message


def _policy_source(iam: Any, caller_arn: str) -> str | None:
    fields = caller_arn.split(":", 5)
    if len(fields) != 6:
        return None
    prefix, partition, service, region, account, resource = fields
    if (
        prefix != "arn"
        or region
        or len(account) != 12
        or not account.isascii()
        or not account.isdecimal()
    ):
        return None
    if service == "iam" and resource.startswith("user/"):
        return caller_arn
    if service != "sts" or not resource.startswith("assumed-role/"):
        return None

    _, _, role_session = resource.partition("/")
    role_name, separator, session_name = role_session.partition("/")
    if not separator or not role_name or not session_name or "/" in session_name:
        return None

    # The STS ARN omits the role path, including the path of Identity Center roles.
    role_arn = iam.get_role(RoleName=role_name).get("Role", {}).get("Arn", "")
    role_prefix = f"arn:{partition}:iam::{account}:role/"
    if role_arn.startswith(role_prefix) and role_arn.rsplit("/", 1)[-1] == role_name:
        return role_arn
    return None


def _simulate(
    iam: Any,
    principal: str,
    permission: str,
    region: str | None,
    arns: list[str],
) -> dict[str, str]:
    parameters: dict[str, Any] = {
        "PolicySourceArn": principal,
        "ActionNames": [permission],
        "ResourceArns": arns,
    }
    if region:
        parameters["ContextEntries"] = [
            {
                "ContextKeyName": "aws:RequestedRegion",
                "ContextKeyValues": [region],
                "ContextKeyType": "string",
            }
        ]

    requested = set(arns)
    results: dict[str, str] = {}
    for page in pages(iam, "simulate_principal_policy", **parameters):
        for result in page.get("EvaluationResults", []):
            if result.get("EvalActionName", "").lower() != permission.lower():
                continue
            # Current responses can aggregate all ARNs at the action level.
            # Older responses can have one top-level entry per resource.
            for detail in result.get("ResourceSpecificResults") or [result]:
                arn = detail.get("EvalResourceName")
                if arn is None and len(arns) == 1:
                    arn = arns[0]
                if arn in requested:
                    results[arn] = _decision(detail, permission)
    return results


def _decision(result: dict[str, Any], permission: str) -> str:
    decision = result.get("EvalResourceDecision", result.get("EvalDecision"))
    if result.get("MissingContextValues"):
        return "unknown"
    if decision == "allowed":
        return "allowed"
    if decision == "explicitDeny" or (
        decision == "implicitDeny" and permission == "iam:DeleteRole"
    ):
        return "denied"
    # An implicit denial for services with resource policies can be incomplete.
    return "unknown"
