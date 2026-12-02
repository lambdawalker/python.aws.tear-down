from types import SimpleNamespace

import boto3
import pytest
from botocore.stub import Stubber

from aws_tear_down._permissions import check_delete_permissions

ACCOUNT = "123456789012"
REGION = "us-west-2"
USER = f"arn:aws:iam::{ACCOUNT}:user/developer"
SSO_NAME = "AWSReservedSSO_Dev_0123456789abcdef"
SSO_ROLE = f"arn:aws:iam::{ACCOUNT}:role/aws-reserved/sso.amazonaws.com/{REGION}/{SSO_NAME}"
SSO_SESSION = f"arn:aws:sts::{ACCOUNT}:assumed-role/{SSO_NAME}/developer"
TARGET_ROLE = f"arn:aws:iam::{ACCOUNT}:role/testhost.app-acceptance-role-a0e3a3c"
FUNCTION = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:hello"
SECOND_FUNCTION = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:worker"
DYNAMO_TABLE = f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/example"
GLOBAL_TABLE = f"arn:aws:dynamodb::{ACCOUNT}:global-table/example"


@pytest.fixture
def aws():
    iam = boto3.client(
        "iam", region_name=REGION, aws_access_key_id="test", aws_secret_access_key="test"
    )

    def client(service, *, region_name, config):
        assert service == "iam"
        assert region_name == REGION
        return iam

    with Stubber(iam) as stub:
        yield SimpleNamespace(client=client), stub
        stub.assert_no_pending_responses()


def target(permission, arn, region=None):
    return SimpleNamespace(permission_targets=((permission, arn),), region=region)


def parameters(principal, permission, arns, region=None):
    request = {
        "PolicySourceArn": principal,
        "ActionNames": [permission],
        "ResourceArns": arns,
    }
    if region:
        request["ContextEntries"] = [
            {
                "ContextKeyName": "aws:RequestedRegion",
                "ContextKeyValues": [region],
                "ContextKeyType": "string",
            }
        ]
    return request


def result(permission, arn, decision, **extra):
    return {
        "EvalActionName": permission,
        "EvalResourceName": arn,
        "EvalDecision": decision,
        **extra,
    }


def test_sso_role_is_resolved_to_its_iam_path(aws):
    session, stub = aws
    stub.add_response(
        "get_role",
        {
            "Role": {
                "Path": f"/aws-reserved/sso.amazonaws.com/{REGION}/",
                "RoleName": SSO_NAME,
                "RoleId": "AROA0123456789ABCDEF",
                "Arn": SSO_ROLE,
                "CreateDate": "2025-01-01T00:00:00Z",
            }
        },
        {"RoleName": SSO_NAME},
    )
    stub.add_response(
        "simulate_principal_policy",
        {"EvaluationResults": [result("iam:DeleteRole", TARGET_ROLE, "allowed")]},
        parameters(SSO_ROLE, "iam:DeleteRole", [TARGET_ROLE]),
    )

    assert check_delete_permissions(
        session,
        SSO_SESSION,
        {"target": target("iam:DeleteRole", TARGET_ROLE)},
        home_region=REGION,
    ) == ({"target": "allowed"}, None)


def test_reads_resource_decisions_across_simulator_pages(aws):
    session, stub = aws
    permission = "lambda:DeleteFunction"
    request = parameters(USER, permission, [FUNCTION, SECOND_FUNCTION], REGION)
    stub.add_response(
        "simulate_principal_policy",
        {
            "EvaluationResults": [
                result(
                    permission,
                    "*",
                    "explicitDeny",
                    ResourceSpecificResults=[
                        {"EvalResourceName": FUNCTION, "EvalResourceDecision": "allowed"},
                    ],
                )
            ],
            "IsTruncated": True,
            "Marker": "next",
        },
        request,
    )
    stub.add_response(
        "simulate_principal_policy",
        {"EvaluationResults": [result(permission, SECOND_FUNCTION, "explicitDeny")]},
        {**request, "Marker": "next"},
    )

    assert check_delete_permissions(
        session,
        USER,
        {
            "hello-key": target(permission, FUNCTION, REGION),
            "worker-key": target(permission, SECOND_FUNCTION, REGION),
        },
        home_region=REGION,
    ) == ({"hello-key": "allowed", "worker-key": "denied"}, None)


@pytest.mark.parametrize(
    ("permission", "decision", "extra", "expected"),
    [
        ("iam:DeleteRole", "implicitDeny", {}, "denied"),
        ("lambda:DeleteFunction", "implicitDeny", {}, "unknown"),
        (
            "iam:DeleteRole",
            "explicitDeny",
            {"MissingContextValues": ["aws:RequestedRegion"]},
            "unknown",
        ),
        (
            "iam:DeleteRole",
            "allowed",
            {"MissingContextValues": ["aws:PrincipalTag/team"]},
            "unknown",
        ),
    ],
)
def test_distinguishes_denials_from_incomplete_policy_context(
    aws, permission, decision, extra, expected
):
    session, stub = aws
    arn = TARGET_ROLE if permission.startswith("iam:") else FUNCTION
    region = None if arn == TARGET_ROLE else REGION
    stub.add_response(
        "simulate_principal_policy",
        {"EvaluationResults": [result(permission, arn, decision, **extra)]},
        parameters(USER, permission, [arn], region),
    )

    assert check_delete_permissions(
        session, USER, {"target": target(permission, arn, region)}, home_region=REGION
    ) == ({"target": expected}, None)


def test_simulates_each_required_action_against_its_own_arn(aws):
    session, stub = aws
    requirements = (
        ("dynamodb:DeleteTable", DYNAMO_TABLE),
        ("dynamodb:DescribeTable", DYNAMO_TABLE),
        ("dynamodb:DescribeGlobalTable", GLOBAL_TABLE),
    )
    for permission, arn in requirements:
        decision = "explicitDeny" if arn == GLOBAL_TABLE else "allowed"
        stub.add_response(
            "simulate_principal_policy",
            {"EvaluationResults": [result(permission, arn, decision)]},
            parameters(USER, permission, [arn], REGION),
        )

    assert check_delete_permissions(
        session,
        USER,
        {"target": SimpleNamespace(permission_targets=requirements, region=REGION)},
        home_region=REGION,
    ) == ({"target": "denied"}, None)


def test_access_denied_on_simulator_leaves_permission_unverified(aws):
    session, stub = aws
    permission = "iam:DeleteRole"
    stub.add_client_error(
        "simulate_principal_policy",
        service_error_code="AccessDenied",
        http_status_code=403,
        expected_params=parameters(USER, permission, [TARGET_ROLE]),
    )

    decisions, message = check_delete_permissions(
        session, USER, {"target": target(permission, TARGET_ROLE)}, home_region=REGION
    )
    assert decisions == {"target": "unknown"}
    assert "iam:SimulatePrincipalPolicy" in message
