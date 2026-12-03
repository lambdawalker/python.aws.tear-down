import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.client import HTTPConnection
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from botocore.exceptions import (
    ClientError,
    EndpointConnectionError,
    TokenRetrievalError,
)

from aws_tear_down import InventoryResult, Resource, _sso, _web, inventory

ACCOUNT = "123456789012"
REGION = "us-east-1"
OTHER_REGION = "us-west-2"
TOKEN_HEADER = "X-AWS-Inventory-Token"
SSO_PROFILE = "Team audit!"
SSO_SECRET = "https://login.example.test/?code=secret-device-token"


class Dashboard:
    def __init__(self, port):
        self.port = port
        self.origin = f"http://127.0.0.1:{port}"
        self.token = None
        self.initial_status, self.initial_html = self.request("GET", "/")
        match = re.search(
            rb'<meta\s+name="aws-inventory-token"\s+content="([^"]+)"',
            self.initial_html,
        )
        assert match is not None
        self.token = match[1].decode("ascii")

    def request(self, method, path, *, body=None, headers=None):
        request_headers = {TOKEN_HEADER: self.token}
        if method == "POST":
            request_headers.update(Origin=self.origin)
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        request_headers = {
            key: value for key, value in request_headers.items() if value is not None
        }
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def post(self, path, payload):
        return self.request("POST", path, body=json.dumps(payload))

    def scan(self, profile=None):
        status, body = self.post("/api/scan", {"profile": profile})
        assert status == 200, body
        return json.loads(body)


class FakeAWS:
    def __init__(self, monkeypatch):
        first = Resource(ACCOUNT, "AWS::EC2::Volume", "vol-123", REGION)
        second = replace(first, region=OTHER_REGION)
        unsupported = Resource(ACCOUNT, "AWS::IAM::Role", "application-role")
        self.inventory = InventoryResult(
            account_id=ACCOUNT,
            partition="aws",
            regions=(REGION, OTHER_REGION),
            resources=(first, second, unsupported),
            issues=(),
            coverage=(),
        )
        self.identity = {"Account": ACCOUNT, "Arn": f"arn:aws:iam::{ACCOUNT}:user/test"}
        self.scans = []
        self.identity_checks = []
        self.identity_outcomes = []
        self.deletions = []
        self.deletion_errors = {}
        self.deletion_attempts = []

        monkeypatch.setattr(_web.boto3, "Session", self.session)
        monkeypatch.setattr(_web, "list_resources", self.scan)
        monkeypatch.setattr(_web, "client", self.client)
        monkeypatch.setattr(_web, "deletion_action", self.action)

    def add_volumes(self, count):
        resources = self.inventory.resources
        volumes = tuple(
            replace(resources[0], resource_id=f"vol-{index:08x}")
            for index in range(count)
        )
        self.inventory = replace(self.inventory, resources=resources + volumes)

    def session(self, profile_name=None, *, botocore_session=None):
        if botocore_session is not None:
            assert botocore_session.get_config_variable(
                "ignore_configured_endpoint_urls"
            )
        return SimpleNamespace(
            profile_name=profile_name,
            region_name=REGION,
        )

    def scan(self, *, session, **options):
        self.scans.append((session, options))
        return self.inventory

    def client(self, session, service, region):
        assert service == "sts"

        def get_caller_identity():
            self.identity_checks.append((session, region))
            outcome = (
                self.identity_outcomes.pop(0)
                if self.identity_outcomes
                else self.identity
            )
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        return SimpleNamespace(get_caller_identity=get_caller_identity)

    def action(self, resource, *args, **kwargs):
        if resource.resource_type != "AWS::EC2::Volume":
            return None

        def execute(session, *, home_region):
            assert home_region == REGION
            self.deletion_attempts.append(resource)
            error = self.deletion_errors.pop(resource, None)
            if error is not None:
                raise error
            self.deletions.append((session, resource))
            return "DeleteVolume accepted"

        return SimpleNamespace(
            confirmation=f"{resource.region}/{resource.resource_id}",
            effect="Delete the EBS volume",
            execute=execute,
        )


@pytest.fixture
def fake_aws(monkeypatch, tmp_path):
    config = tmp_path / "config"
    config.write_text(
        "[profile audit]\nregion = us-east-1\n[profile cleanup]\nregion = us-east-1\n"
    )
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    return FakeAWS(monkeypatch)


@pytest.fixture
def dashboard(fake_aws):
    with _web.create_server({"regions": (REGION, OTHER_REGION)}, port=0) as server:
        assert server.server_address[0] == "127.0.0.1"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield Dashboard(server.server_port)
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def sso_scan(fake_aws, monkeypatch, tmp_path):
    config = tmp_path / "config"
    config.write_text(
        "[default]\nsso_session = login\nsso_account_id = 123456789012\n"
        "sso_role_name = ReadOnly\n"
        f'[profile "{SSO_PROFILE}"]\nsso_session = login\n'
        "sso_account_id = 123456789012\nsso_role_name = ReadOnly\n"
        f"[profile deploy]\nsource_profile = {SSO_PROFILE}\n"
        "role_arn = arn:aws:iam::123456789012:role/release\n"
        "[profile unrelated]\nregion = us-east-1\n"
        "[sso-session login]\nsso_region = us-east-1\n"
        "sso_start_url = https://example.awsapps.com/start\n"
    )
    for name in ("AWS_DEFAULT_PROFILE", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)

    state = SimpleNamespace(
        error=TokenRetrievalError(provider="sso", error_msg=SSO_SECRET),
        authenticated=False,
        calls=[],
    )

    def identity():
        raise state.error

    def scan(**options):
        if state.authenticated:
            return fake_aws.scan(**options)
        return inventory.list_resources(**options)

    def get_aws(name):
        assert name in {"aws", "aws.exe"}
        return "/fake tools/aws"

    def login(args, **kwargs):
        state.calls.append((args, kwargs))
        state.authenticated = True
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(
        inventory, "client", lambda *args: SimpleNamespace(get_caller_identity=identity)
    )
    monkeypatch.setattr(_web, "list_resources", scan)
    monkeypatch.setattr(_sso.shutil, "which", get_aws)
    monkeypatch.setattr(_sso.subprocess, "run", login)
    return state


def delete_payload(scan, index=0):
    delete = scan["resources"][index]["delete"]
    return {
        "scan_id": scan["scan_id"],
        "resource_id": delete["id"],
        "confirmation": delete["confirmation"],
    }


def batch_payload(scan, resource_ids=None):
    if resource_ids is None:
        resource_ids = [
            resource["delete"]["id"]
            for resource in scan["resources"]
            if "delete" in resource
        ]
    return {
        "scan_id": scan["scan_id"],
        "resource_ids": resource_ids,
        "confirmation": f"DELETE {len(resource_ids)}",
    }


def test_opening_dashboard_and_listing_profiles_do_not_scan(
    dashboard, fake_aws, monkeypatch
):
    monkeypatch.setenv("AWS_PROFILE", "missing-profile")
    assert dashboard.initial_status == 200
    status, body = dashboard.request("GET", "/api/profiles")
    assert status == 200
    assert json.loads(body) == {
        "profiles": ["audit", "cleanup"],
        "preferred_profile": None,
    }
    assert fake_aws.scans == fake_aws.identity_checks == fake_aws.deletions == []


@pytest.mark.parametrize(
    ("method", "path", "headers"),
    [
        ("GET", "/", {"Host": "localhost"}),
        ("GET", "/api/profiles", {TOKEN_HEADER: None}),
        ("GET", "/api/profiles", {TOKEN_HEADER: "wrong"}),
        ("GET", "/api/profiles", {"Host": "127.0.0.1"}),
        ("POST", "/api/scan", {"Origin": None}),
        ("POST", "/api/scan", {"Origin": "http://127.0.0.1"}),
        ("POST", "/api/sso-login", {TOKEN_HEADER: None}),
        ("POST", "/api/sso-login", {"Origin": "https://example.test"}),
        ("POST", "/api/delete-permissions", {TOKEN_HEADER: None}),
        ("POST", "/api/delete-permissions", {"Origin": "https://example.test"}),
        ("POST", "/api/delete", {"Origin": "https://example.test"}),
        ("POST", "/api/delete", {TOKEN_HEADER: None}),
        ("POST", "/api/delete-batch", {"Origin": "https://example.test"}),
        ("POST", "/api/delete-batch", {TOKEN_HEADER: None}),
    ],
)
def test_api_rejects_untrusted_requests(dashboard, fake_aws, method, path, headers):
    status, _ = dashboard.request(method, path, headers=headers)
    assert status == 403
    assert fake_aws.scans == fake_aws.identity_checks == fake_aws.deletions == []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/scan", "{"),
        ("/api/scan", "null"),
        ("/api/scan", '{"profile": 1}'),
        ("/api/sso-login", "{}"),
        ("/api/sso-login", '{"profile": false}'),
        ("/api/sso-login", '{"profile": "audit", "command": "sso-login"}'),
        ("/api/delete-permissions", "{}"),
        ("/api/delete-permissions", '{"scan_id": false}'),
        ("/api/delete-permissions", '{"scan_id": "a", "resource_ids": []}'),
        ("/api/delete", "{}"),
        ("/api/delete", '{"scan_id": "a", "resource_id": "b", "confirmation": []}'),
    ],
)
def test_api_rejects_invalid_input_before_using_aws(dashboard, fake_aws, path, body):
    status, _ = dashboard.request("POST", path, body=body)
    assert status == 400
    assert fake_aws.scans == fake_aws.identity_checks == fake_aws.deletions == []


def test_scan_returns_inventory_and_actions_for_requested_profile(dashboard, fake_aws):
    result = dashboard.scan("audit")

    session, options = fake_aws.scans[0]
    assert session.profile_name == result.pop("profile") == "audit"
    assert options["regions"] == (REGION, OTHER_REGION)
    assert result.pop("scan_id")
    first, second, unsupported = result["resources"]
    first_delete = first.pop("delete")
    second_delete = second.pop("delete")
    assert first_delete["id"] != second_delete["id"]
    assert first_delete["effect"] == "Delete the EBS volume"
    assert first_delete["confirmation"] == "us-east-1/vol-123"
    assert unsupported.pop("delete", None) is None
    assert result == json.loads(json.dumps(fake_aws.inventory.to_dict()))


def test_permission_check_uses_only_the_active_scan_actions(
    dashboard, fake_aws, monkeypatch
):
    old_scan = dashboard.scan("audit")
    current_scan = dashboard.scan("cleanup")
    payload = {"scan_id": current_scan["scan_id"]}
    first, second = batch_payload(current_scan)["resource_ids"]
    checked = []

    def check(session, caller_arn, actions, *, home_region):
        assert session is fake_aws.scans[-1][0]
        assert caller_arn == fake_aws.identity["Arn"]
        assert home_region == REGION
        checked.append(list(actions))
        decisions = {key: "allowed" if key == first else "denied" for key in actions}
        return decisions, None

    monkeypatch.setattr(_web, "check_delete_permissions", check)
    status, body = dashboard.post(
        "/api/delete-permissions", {"scan_id": old_scan["scan_id"]}
    )
    assert status == 409
    assert json.loads(body)["requires_scan"] is True
    assert fake_aws.identity_checks == checked == []

    status, body = dashboard.post("/api/delete-permissions", payload)
    assert status == 200, body
    assert json.loads(body) == {
        "results": [
            {"resource_id": first, "status": "allowed"},
            {"resource_id": second, "status": "denied"},
        ]
    }
    assert checked == [[first, second]]
    assert fake_aws.deletion_attempts == []

    assert dashboard.post("/api/delete", delete_payload(current_scan))[0] == 200
    status, body = dashboard.post("/api/delete-permissions", payload)
    assert status == 200, body
    assert json.loads(body)["results"] == [{"resource_id": second, "status": "denied"}]
    assert checked == [[first, second], [second]]


def test_permission_check_rejects_changed_aws_identity(
    dashboard, fake_aws, monkeypatch
):
    scan = dashboard.scan("cleanup")
    fake_aws.identity = {
        "Account": "109876543210",
        "Arn": "arn:aws:iam::109876543210:user/other",
    }

    def unexpected_check(*args, **kwargs):
        pytest.fail("Simulation must not use credentials for another account")

    monkeypatch.setattr(_web, "check_delete_permissions", unexpected_check)
    status, body = dashboard.post(
        "/api/delete-permissions", {"scan_id": scan["scan_id"]}
    )
    assert status == 409
    error = json.loads(body)
    assert "The AWS account changed." in error["error"]
    assert error["requires_scan"] is True
    assert dashboard.post("/api/delete", delete_payload(scan))[0] == 409
    assert fake_aws.deletion_attempts == []


def test_permission_check_shares_scan_and_delete_lock(dashboard, fake_aws, monkeypatch):
    scan = dashboard.scan("cleanup")
    payload = {"scan_id": scan["scan_id"]}
    started, release = Event(), Event()

    def blocked_check(session, caller_arn, actions, *, home_region):
        started.set()
        assert release.wait(timeout=5)
        return {key: "unknown" for key in actions}, "Simulation unavailable."

    monkeypatch.setattr(_web, "check_delete_permissions", blocked_check)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(dashboard.post, "/api/delete-permissions", payload)
        try:
            assert started.wait(timeout=5)
            status, body = dashboard.post("/api/delete-permissions", payload)
            assert status == 409
            assert set(json.loads(body)) == {"error"}
            assert dashboard.post("/api/scan", {"profile": "audit"})[0] == 409
            assert dashboard.post("/api/delete", delete_payload(scan))[0] == 409
            assert fake_aws.deletion_attempts == []
        finally:
            release.set()
        status, body = pending.result()
        assert status == 200, body
        assert json.loads(body) == {
            "results": [
                {"resource_id": key, "status": "unknown"}
                for key in batch_payload(scan)["resource_ids"]
            ],
            "message": "Simulation unavailable.",
        }


def test_delete_targets_one_active_scan_row_once(dashboard, fake_aws):
    old_scan = dashboard.scan("audit")
    current_scan = dashboard.scan("cleanup")
    assert old_scan["scan_id"] != current_scan["scan_id"]
    current_target = delete_payload(current_scan, index=1)

    assert dashboard.post("/api/delete", delete_payload(old_scan))[0] == 409
    unknown_target = {**current_target, "resource_id": "not-a-scan-resource"}
    assert dashboard.post("/api/delete", unknown_target)[0] == 409
    wrong_confirmation = {
        **current_target,
        "confirmation": current_target["confirmation"] + " ",
    }
    assert dashboard.post("/api/delete", wrong_confirmation)[0] == 400
    assert fake_aws.deletions == []

    status, body = dashboard.post("/api/delete", current_target)
    assert status == 200, body
    response = json.loads(body)
    assert set(response) == {"message"}
    assert response["message"]
    assert dashboard.post("/api/delete", current_target)[0] == 409
    [(session, resource)] = fake_aws.deletions
    assert session.profile_name == "cleanup"
    assert resource == fake_aws.inventory.resources[1]
    assert fake_aws.identity_checks[-1][0] is session

    other_target = delete_payload(current_scan, index=0)
    assert dashboard.post("/api/delete", other_target)[0] == 200
    assert [resource for _, resource in fake_aws.deletions] == [
        fake_aws.inventory.resources[1],
        fake_aws.inventory.resources[0],
    ]


@pytest.mark.parametrize(
    ("account", "partition"), [("109876543210", "aws"), (ACCOUNT, "aws-cn")]
)
def test_delete_rechecks_aws_identity(dashboard, fake_aws, account, partition):
    scan = dashboard.scan("cleanup")
    initial_identity = fake_aws.identity
    fake_aws.identity = {
        "Account": account,
        "Arn": f"arn:{partition}:iam::{account}:user/other",
    }

    assert dashboard.post("/api/delete", delete_payload(scan))[0] == 409
    fake_aws.identity = initial_identity
    assert dashboard.post("/api/delete", delete_payload(scan))[0] == 409
    assert fake_aws.deletions == []


def test_failed_scan_reports_aws_error_and_invalidates_old_actions(
    dashboard, fake_aws, monkeypatch
):
    scan = dashboard.scan("cleanup")

    def fail_scan(**options):
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetCallerIdentity")

    monkeypatch.setattr(_web, "list_resources", fail_scan)

    assert dashboard.post("/api/scan", {"profile": "audit"})[0] == 502
    assert dashboard.post("/api/delete", delete_payload(scan))[0] == 409
    assert fake_aws.deletions == []


@pytest.mark.parametrize(
    ("profile", "login_profile"),
    [(SSO_PROFILE, SSO_PROFILE), ("deploy", SSO_PROFILE), (None, "default")],
)
def test_sso_login_recovers_failed_scan(dashboard, sso_scan, profile, login_profile):
    request = {"profile": profile}
    assert dashboard.post("/api/sso-login", request)[0] == 409
    status, body = dashboard.post("/api/scan", request)
    assert status == 401
    error = json.loads(body)
    assert error["sso_profile"] == login_profile
    assert "TokenRetrievalError" in error["diagnostic"]
    assert "GetCallerIdentity" in error["diagnostic"]
    assert SSO_SECRET.encode() not in body

    assert dashboard.post("/api/sso-login", {"profile": "unrelated"})[0] == 409
    assert dashboard.request(
        "POST",
        "/api/sso-login",
        body=json.dumps(request),
        headers={TOKEN_HEADER: None},
    )[0] == 403
    assert sso_scan.calls == []

    status, body = dashboard.post("/api/sso-login", request)
    assert status == 200
    assert json.loads(body)["message"]
    [(args, kwargs)] = sso_scan.calls
    assert args == [
        "/fake tools/aws",
        "sso",
        "login",
        f"--profile={login_profile}",
        "--no-cli-pager",
        "--no-cli-auto-prompt",
    ]
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["timeout"] == 300
    assert kwargs["check"] is True
    assert not kwargs.get("shell", False)
    assert kwargs["env"]["AWS_IGNORE_CONFIGURED_ENDPOINT_URLS"] == "true"
    assert dashboard.post("/api/sso-login", request)[0] == 409
    assert dashboard.scan(profile)["profile"] == profile


def test_non_sso_failure_stales_preceding_sso_login(dashboard, sso_scan):
    profile = {"profile": SSO_PROFILE}
    assert dashboard.post("/api/scan", profile)[0] == 401
    sso_scan.error = TokenRetrievalError(provider="login", error_msg=SSO_SECRET)

    status, body = dashboard.post("/api/scan", profile)
    assert status >= 400
    error = json.loads(body)
    assert "sso_profile" not in error
    assert "TokenRetrievalError" in error["diagnostic"]
    assert SSO_SECRET.encode() not in body
    assert dashboard.post("/api/sso-login", profile)[0] == 409
    assert sso_scan.calls == []


def test_identity_diagnostic_keeps_aws_code_and_request_id(dashboard, sso_scan):
    sso_scan.error = ClientError(
        {
            "Error": {"Code": "AccessDenied", "Message": SSO_SECRET},
            "ResponseMetadata": {"RequestId": "test-request-123"},
        },
        "GetCallerIdentity",
    )

    status, body = dashboard.post("/api/scan", {"profile": SSO_PROFILE})
    assert status >= 400
    error = json.loads(body)
    assert "sso_profile" not in error
    for value in ("GetCallerIdentity", "AccessDenied", "test-request-123"):
        assert value in error["diagnostic"]
    assert SSO_SECRET.encode() not in body


@pytest.mark.parametrize(
    ("failure", "status"),
    [("missing", 503), ("timeout", 504), ("exit", 502), ("launch", 502)],
)
def test_failed_sso_login_is_safe_and_can_be_retried(
    dashboard, sso_scan, monkeypatch, failure, status
):
    request = {"profile": "deploy"}
    assert dashboard.post("/api/scan", request)[0] == 401

    def fail(args, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"], output=SSO_SECRET)
        if failure == "exit":
            raise subprocess.CalledProcessError(17, args, stderr=SSO_SECRET)
        raise OSError(SSO_SECRET)

    with monkeypatch.context() as patch:
        if failure == "missing":
            patch.setattr(_sso.shutil, "which", lambda _name: None)
        else:
            patch.setattr(_sso.subprocess, "run", fail)
        response_status, body = dashboard.post("/api/sso-login", request)
    assert response_status == status
    error = json.loads(body)
    assert error["sso_profile"] == SSO_PROFILE
    assert error["diagnostic"]
    assert SSO_SECRET.encode() not in body
    assert dashboard.post("/api/sso-login", request)[0] == 200
    assert dashboard.scan("deploy")["profile"] == "deploy"


def test_delete_reports_aws_rejection(dashboard, fake_aws, monkeypatch):
    def fail_delete(session, *, home_region):
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "DeleteVolume")

    def rejected_action(resource, *args, **kwargs):
        action = fake_aws.action(resource, *args, **kwargs)
        if action is not None:
            action.execute = fail_delete
        return action

    monkeypatch.setattr(_web, "deletion_action", rejected_action)
    scan = dashboard.scan("audit")

    status, body = dashboard.post("/api/delete", delete_payload(scan))
    assert status == 502
    assert "AccessDenied" in json.loads(body)["error"]


def test_scan_blocks_concurrent_scan_and_delete(dashboard, fake_aws, monkeypatch):
    scan = dashboard.scan("cleanup")
    started, release = Event(), Event()

    def blocked_scan(**options):
        started.set()
        assert release.wait(timeout=5)
        return fake_aws.scan(**options)

    monkeypatch.setattr(_web, "list_resources", blocked_scan)

    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(dashboard.scan, "audit")
        try:
            assert started.wait(timeout=5)
            assert dashboard.post("/api/scan", {"profile": "cleanup"})[0] == 409
            assert dashboard.post("/api/delete", delete_payload(scan))[0] == 409
            status, body = dashboard.post("/api/delete-batch", batch_payload(scan))
            assert status == 409
            assert "current operation" in json.loads(body)["error"]
            assert fake_aws.deletions == []
        finally:
            release.set()
        assert pending.result()["profile"] == "audit"


@pytest.mark.parametrize(
    ("failure", "message", "expected_attempts"),
    [
        (
            _web.DeletionBlocked("DynamoDB deletion protection is enabled."),
            "DynamoDB deletion protection is enabled.",
            2,
        ),
        (
            EndpointConnectionError(endpoint_url="https://ec2.us-east-1.amazonaws.com"),
            "Could not verify the AWS deletion response.",
            1,
        ),
    ],
)
def test_delete_reports_blocked_or_unverified_request(
    dashboard, fake_aws, monkeypatch, failure, message, expected_attempts
):
    attempts = []

    def fail_delete(session, *, home_region):
        attempts.append(session)
        raise failure

    def failed_action(resource, *args, **kwargs):
        action = fake_aws.action(resource, *args, **kwargs)
        if action is not None:
            action.execute = fail_delete
        return action

    monkeypatch.setattr(_web, "deletion_action", failed_action)
    scan = dashboard.scan("audit")
    request = delete_payload(scan)
    status, response = dashboard.post("/api/delete", request)
    assert status == 409
    assert message in json.loads(response)["error"]

    assert dashboard.post("/api/delete", request)[0] == 409
    assert len(attempts) == expected_attempts


def test_delete_batch_preflights_every_resource_before_using_aws(dashboard, fake_aws):
    stale_scan = dashboard.scan("audit")
    scan = dashboard.scan("cleanup")
    request = batch_payload(scan)
    first, _ = request["resource_ids"]

    for invalid_request, expected_status in (
        (batch_payload(stale_scan), 409),
        (batch_payload(scan, [first, "not-a-scan-resource"]), 409),
        (batch_payload(scan, [first, first]), 400),
        (batch_payload(scan, [first]), 400),
        (batch_payload(scan, [first, []]), 400),
        ({**request, "confirmation": "DELETE 2 "}, 400),
        ({**request, "confirmation": "DELETE 3"}, 400),
        ({**request, "extra": True}, 400),
    ):
        status, body = dashboard.post("/api/delete-batch", invalid_request)
        assert status == expected_status
        error = json.loads(body)
        if invalid_request["scan_id"] == stale_scan["scan_id"]:
            assert error.pop("requires_scan") is True
        assert set(error) == {"error"}

    assert fake_aws.identity_checks == fake_aws.deletion_attempts == []


def test_delete_batch_reports_ordered_results_and_allows_retries_for_failed_rows(
    dashboard, fake_aws
):
    fake_aws.add_volumes(2)
    first, second, _, third, fourth = fake_aws.inventory.resources
    fake_aws.deletion_errors[second] = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "Missing delete permission."}},
        "DeleteVolume",
    )
    fake_aws.deletion_errors[third] = _web.DeletionBlocked(
        "Deletion protection enabled."
    )
    scan = dashboard.scan("cleanup")
    request = batch_payload(scan)
    keys = request["resource_ids"]
    keys.reverse()

    status, body = dashboard.post("/api/delete-batch", request)
    assert status == 200, body
    result = json.loads(body)
    assert result["requires_scan"] is False
    assert [row["resource_id"] for row in result["results"]] == keys
    assert [row["status"] for row in result["results"]] == [
        "requested",
        "failed",
        "failed",
        "requested",
    ]
    assert "Deletion protection enabled." in result["results"][1]["message"]
    assert "AccessDenied" in result["results"][2]["message"]
    assert fake_aws.deletion_attempts == [fourth, third, second, first]
    session, _ = fake_aws.scans[0]
    assert fake_aws.identity_checks == [(session, REGION)] * 4
    assert fake_aws.deletions == [(session, fourth), (session, first)]

    assert dashboard.post("/api/delete-batch", request)[0] == 409
    assert dashboard.post("/api/delete", delete_payload(scan))[0] == 409
    assert len(fake_aws.identity_checks) == len(fake_aws.deletion_attempts) == 4

    status, body = dashboard.post("/api/delete-batch", batch_payload(scan, keys[1:3]))
    assert status == 200, body
    assert [row["status"] for row in json.loads(body)["results"]] == [
        "requested",
        "requested",
    ]
    assert fake_aws.deletions[-2:] == [(session, third), (session, second)]


@pytest.mark.parametrize(
    "failure",
    [
        EndpointConnectionError(endpoint_url="https://ec2.us-east-1.amazonaws.com"),
        ClientError({"ResponseMetadata": {"HTTPStatusCode": 503}}, "DeleteVolume"),
    ],
)
def test_delete_batch_stops_after_an_unverified_write(dashboard, fake_aws, failure):
    fake_aws.add_volumes(1)
    first, second, *_ = fake_aws.inventory.resources
    fake_aws.deletion_errors[second] = failure
    scan = dashboard.scan("cleanup")
    request = batch_payload(scan)

    status, body = dashboard.post("/api/delete-batch", request)
    assert status == 200, body
    result = json.loads(body)
    assert result["requires_scan"] is True
    assert [row["resource_id"] for row in result["results"]] == request["resource_ids"]
    assert [row["status"] for row in result["results"]] == [
        "requested",
        "unverified",
        "skipped",
    ]
    assert "Could not verify" in result["results"][1]["message"]
    assert dashboard.post("/api/delete-batch", request)[0] == 409
    assert dashboard.post("/api/delete", delete_payload(scan, index=3))[0] == 409
    assert fake_aws.deletion_attempts == [first, second]


@pytest.mark.parametrize(
    ("identity_failure", "error_status", "message"),
    [
        ({"Account": "109876543210"}, 409, "The AWS account changed."),
        (
            EndpointConnectionError(endpoint_url="https://sts.us-east-1.amazonaws.com"),
            502,
            "Check your AWS profile and credentials.",
        ),
    ],
)
@pytest.mark.parametrize("after_first_request", [False, True])
def test_delete_batch_stops_when_aws_identity_cannot_be_verified(
    dashboard, fake_aws, identity_failure, error_status, message, after_first_request
):
    fake_aws.add_volumes(1)
    if after_first_request:
        fake_aws.identity_outcomes.append(fake_aws.identity)
    fake_aws.identity_outcomes.append(identity_failure)
    scan = dashboard.scan("cleanup")
    request = batch_payload(scan)

    status, body = dashboard.post("/api/delete-batch", request)
    result = json.loads(body)
    if after_first_request:
        assert status == 200, body
        assert result["requires_scan"] is True
        assert [row["resource_id"] for row in result["results"]] == request[
            "resource_ids"
        ]
        assert [row["status"] for row in result["results"]] == [
            "requested",
            "skipped",
            "skipped",
        ]
        assert message in result["results"][1]["message"]
        assert fake_aws.deletion_attempts == [fake_aws.inventory.resources[0]]
    else:
        assert status == error_status, body
        assert message in result["error"]
        assert fake_aws.deletion_attempts == []

    assert dashboard.post("/api/delete-batch", request)[0] == 409
    assert dashboard.post("/api/delete", delete_payload(scan, index=1))[0] == 409
