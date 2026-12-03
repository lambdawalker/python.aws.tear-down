"""Serve the inventory dashboard on the loopback interface."""

import json
import re
import subprocess
import sys
import webbrowser
from dataclasses import dataclass
from hmac import compare_digest
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from secrets import token_urlsafe
from threading import Lock
from typing import Any, cast

import boto3
from botocore.exceptions import ClientError
from botocore.session import Session, get_session

from ._delete import DeleteAction, DeletionBlocked, deletion_action
from ._permissions import check_delete_permissions
from ._report import render_html
from ._scan import AWS_ERRORS, aws_issue, client
from ._sso import is_sso_token_error, run_sso_login, sso_profile
from .inventory import InventoryError, list_resources

_LOOPBACK = "127.0.0.1"
_TOKEN_HEADER = "X-AWS-Inventory-Token"
_MAX_BODY = 16_384
_DELETE_REQUESTED = "Scan again to check the resource."
_RESOURCE_UNAVAILABLE = "This resource is unavailable for deletion. Scan again."
_DIAGNOSTIC_VALUE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


@dataclass
class _Scan:
    id: str
    session: boto3.Session
    account_id: str
    partition: str
    home_region: str
    actions: dict[str, DeleteAction]


class _RequestError(Exception):
    def __init__(
        self,
        status: HTTPStatus,
        message: str,
        *,
        requires_scan: bool = False,
        diagnostic: str | None = None,
        sso_profile: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.requires_scan = requires_scan
        self.diagnostic = diagnostic
        self.sso_profile = sso_profile


class _UnverifiedDeletion(_RequestError):
    """AWS may have applied the deletion even though the response failed."""


def _aws_error_message(method: str, error: Exception) -> str:
    issue = aws_issue("dashboard", None, method, error)
    # Do not respond with raw request data from SDK transport errors.
    message = (
        issue.message
        if isinstance(error, ClientError)
        else "Check your AWS profile and credentials."
    )
    return f"{issue.code}. {message}"


def _credential_diagnostic(operation: str, error: Exception) -> str:
    code = type(error).__name__
    request_id = None
    if isinstance(error, ClientError):
        service_code = error.response.get("Error", {}).get("Code")
        if isinstance(service_code, str) and _DIAGNOSTIC_VALUE.fullmatch(service_code):
            code = service_code
        request_id = error.response.get("ResponseMetadata", {}).get("RequestId")
    diagnostic = f"{operation} · {code}"
    if isinstance(request_id, str) and _DIAGNOSTIC_VALUE.fullmatch(request_id):
        diagnostic += f" · Request ID {request_id}"
    return diagnostic


def _requested_profile(data: dict[str, Any]) -> str | None:
    profile = data.get("profile")
    if set(data) != {"profile"} or (
        profile is not None and (not isinstance(profile, str) or not profile)
    ):
        raise _RequestError(HTTPStatus.BAD_REQUEST, "Choose an AWS profile.")
    return profile


class DashboardServer(ThreadingHTTPServer):
    """One running local dashboard with one active inventory snapshot."""

    def __init__(
        self,
        scan_options: dict[str, Any],
        preferred_profile: str | None,
        port: int,
    ) -> None:
        self.scan_options = dict(scan_options)
        self.preferred_profile = preferred_profile
        self.token = token_urlsafe(32)
        self.active: _Scan | None = None
        self._pending_sso_login: tuple[str | None, str] | None = None
        self.lock = Lock()
        self.html = render_html(None).replace(
            "</head>",
            f'<meta name="aws-inventory-token" content="{self.token}">\n</head>',
            1,
        )
        super().__init__((_LOOPBACK, port), _DashboardRequest)

    @property
    def authority(self) -> str:
        return (
            _LOOPBACK if self.server_port == 80 else f"{_LOOPBACK}:{self.server_port}"
        )

    @property
    def url(self) -> str:
        return f"http://{self.authority}"

    def profiles(self) -> dict[str, Any]:
        return {
            "profiles": sorted(set(get_session().available_profiles)),
            "preferred_profile": self.preferred_profile,
        }

    def scan(self, data: dict[str, Any]) -> dict[str, Any]:
        profile = _requested_profile(data)
        self.active = None
        self._pending_sso_login = None
        sdk_session = get_session()
        sdk_session.set_config_variable("ignore_configured_endpoint_urls", True)
        try:
            session = boto3.Session(profile_name=profile, botocore_session=sdk_session)
        except AWS_ERRORS as error:
            raise _RequestError(
                HTTPStatus.BAD_GATEWAY,
                "Could not load the AWS profile. Check its AWS CLI configuration.",
                diagnostic=_credential_diagnostic("AWS profile setup", error),
            ) from error
        try:
            inventory = list_resources(session=session, **self.scan_options)
        except InventoryError as error:
            cause = error.__cause__
            if not isinstance(cause, AWS_ERRORS):
                raise
            raise self._account_identity_error(sdk_session, profile, cause) from error
        report = inventory.to_dict()
        actions = {}
        for resource, entry in zip(
            inventory.resources, report["resources"], strict=True
        ):
            if resource.account_id != inventory.account_id:
                continue
            action = deletion_action(resource, inventory.partition)
            if action is not None:
                key = token_urlsafe(20)
                actions[key] = action
                entry["delete"] = {
                    "id": key,
                    "confirmation": action.confirmation,
                    "effect": action.effect,
                }

        regions = self.scan_options.get("regions")
        home_region = (
            self.scan_options.get("home_region")
            or session.region_name
            or (min(regions) if regions else "us-east-1")
        )
        self.active = _Scan(
            token_urlsafe(20),
            session,
            inventory.account_id,
            inventory.partition,
            home_region,
            actions,
        )
        report["scan_id"] = self.active.id
        report["profile"] = profile
        return report

    def _account_identity_error(
        self, session: Session, profile: str | None, error: Exception
    ) -> _RequestError:
        diagnostic = _credential_diagnostic("STS GetCallerIdentity", error)
        if is_sso_token_error(error) and (login_profile := sso_profile(session, profile)):
            self._pending_sso_login = (profile, login_profile)
            return _RequestError(
                HTTPStatus.UNAUTHORIZED,
                "AWS IAM Identity Center needs a new sign-in before you can scan.",
                diagnostic=diagnostic,
                sso_profile=login_profile,
            )
        return _RequestError(
            HTTPStatus.BAD_REQUEST,
            "Could not verify AWS account identity. Check the selected profile and its credentials.",
            diagnostic=diagnostic,
        )

    def sso_login(self, data: dict[str, Any]) -> dict[str, str]:
        profile = _requested_profile(data)
        pending = self._pending_sso_login
        if pending is None or profile != pending[0]:
            raise _RequestError(
                HTTPStatus.CONFLICT,
                "Scan the selected profile before signing in.",
                requires_scan=True,
            )
        login_profile = pending[1]
        try:
            run_sso_login(login_profile)
        except FileNotFoundError as error:
            raise _RequestError(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "Install AWS CLI v2 and make sure it is on PATH, then retry sign-in.",
                diagnostic="AWS CLI v2 executable unavailable",
                sso_profile=login_profile,
            ) from error
        except subprocess.TimeoutExpired as error:
            raise _RequestError(
                HTTPStatus.GATEWAY_TIMEOUT,
                "AWS sign-in timed out. Retry and finish signing in in the browser.",
                diagnostic="AWS CLI SSO login exceeded five minutes",
                sso_profile=login_profile,
            ) from error
        except subprocess.CalledProcessError as error:
            raise _RequestError(
                HTTPStatus.BAD_GATEWAY,
                "AWS sign-in did not finish. Check the terminal that launched the dashboard.",
                diagnostic=f"AWS CLI SSO login exited with status {error.returncode}",
                sso_profile=login_profile,
            ) from error
        except OSError as error:
            raise _RequestError(
                HTTPStatus.BAD_GATEWAY,
                "Could not start AWS CLI v2. Check that it is available and can run.",
                diagnostic=f"AWS CLI launch failed ({type(error).__name__})",
                sso_profile=login_profile,
            ) from error
        self._pending_sso_login = None
        return {"message": "AWS sign-in completed."}

    def delete_permissions(self, data: dict[str, Any]) -> dict[str, Any]:
        if set(data) != {"scan_id"} or not isinstance(data["scan_id"], str):
            raise _RequestError(
                HTTPStatus.BAD_REQUEST, "Invalid delete permission check request."
            )

        scan = self._active_scan(data["scan_id"])
        caller_arn = self._check_identity(scan)
        decisions, message = check_delete_permissions(
            scan.session, caller_arn, scan.actions, home_region=scan.home_region
        )
        response: dict[str, Any] = {
            "results": [
                {"resource_id": key, "status": status}
                for key, status in decisions.items()
            ]
        }
        if message is not None:
            response["message"] = message
        return response

    def delete(self, data: dict[str, Any]) -> dict[str, str]:
        if set(data) != {"scan_id", "resource_id", "confirmation"} or any(
            not isinstance(value, str) for value in data.values()
        ):
            raise _RequestError(HTTPStatus.BAD_REQUEST, "Invalid deletion request.")

        scan = self._active_scan(data["scan_id"])
        key = data["resource_id"]
        action = scan.actions.get(key)
        if action is None:
            raise _RequestError(HTTPStatus.CONFLICT, _RESOURCE_UNAVAILABLE)
        if data["confirmation"] != action.confirmation:
            raise _RequestError(
                HTTPStatus.BAD_REQUEST, "The confirmation does not match the resource."
            )

        self._check_identity(scan)
        self._request_deletion(scan, key)
        return {"message": _DELETE_REQUESTED}

    def delete_batch(self, data: dict[str, Any]) -> dict[str, Any]:
        keys = data.get("resource_ids")
        if (
            set(data) != {"scan_id", "resource_ids", "confirmation"}
            or not isinstance(data["scan_id"], str)
            or not isinstance(data["confirmation"], str)
            or not isinstance(keys, list)
            or len(keys) < 2
            or any(not isinstance(key, str) for key in keys)
            or len(set(keys)) != len(keys)
        ):
            raise _RequestError(
                HTTPStatus.BAD_REQUEST, "Invalid batch deletion request."
            )

        scan = self._active_scan(data["scan_id"])
        if any(key not in scan.actions for key in keys):
            raise _RequestError(HTTPStatus.CONFLICT, _RESOURCE_UNAVAILABLE)
        if data["confirmation"] != f"DELETE {len(keys)}":
            raise _RequestError(
                HTTPStatus.BAD_REQUEST,
                "The confirmation does not match the number of selected resources.",
            )

        results = []
        for key in keys:
            try:
                self._check_identity(scan)
            except _RequestError as error:
                if not results:
                    self.active = None
                    raise
                status, message = "skipped", str(error)
            else:
                try:
                    self._request_deletion(scan, key)
                except _UnverifiedDeletion as error:
                    status, message = "unverified", str(error)
                except _RequestError as error:
                    status, message = "failed", str(error)
                except ClientError as error:
                    status, message = "failed", _aws_error_message("POST", error)
                else:
                    status, message = "requested", _DELETE_REQUESTED

            results.append({"resource_id": key, "status": status, "message": message})
            if status in {"skipped", "unverified"}:
                self.active = None
                results.extend(
                    {
                        "resource_id": remaining,
                        "status": "skipped",
                        "message": "Scan again before requesting deletion.",
                    }
                    for remaining in keys[len(results) :]
                )
                return {"results": results, "requires_scan": True}

        return {"results": results, "requires_scan": False}

    def _active_scan(self, scan_id: str) -> _Scan:
        scan = self.active
        if scan is None or scan_id != scan.id:
            raise _RequestError(
                HTTPStatus.CONFLICT,
                "Scan again to select a current resource.",
                requires_scan=True,
            )
        return scan

    def _check_identity(self, scan: _Scan) -> str:
        try:
            sts = client(scan.session, "sts", scan.home_region)
            identity = sts.get_caller_identity()
        except AWS_ERRORS as error:
            raise _RequestError(
                HTTPStatus.BAD_GATEWAY, _aws_error_message("POST", error)
            ) from error
        arn = identity.get("Arn")
        if (
            identity.get("Account") != scan.account_id
            or not isinstance(arn, str)
            or arn.split(":", 2)[:2] != ["arn", scan.partition]
        ):
            self.active = None
            raise _RequestError(
                HTTPStatus.CONFLICT,
                "The AWS account changed. Scan again before continuing.",
                requires_scan=True,
            )
        return arn

    def _request_deletion(self, scan: _Scan, key: str) -> None:
        try:
            scan.actions[key].execute(scan.session, home_region=scan.home_region)
        except DeletionBlocked as error:
            raise _RequestError(HTTPStatus.CONFLICT, str(error)) from error
        except AWS_ERRORS as error:
            if isinstance(error, ClientError):
                status = error.response.get("ResponseMetadata", {}).get(
                    "HTTPStatusCode", 0
                )
                if status < 500:
                    raise
            # AWS may have applied a request even if the response was lost.
            del scan.actions[key]
            raise _UnverifiedDeletion(
                HTTPStatus.CONFLICT,
                "Could not verify the AWS deletion response. Scan again to check the resource.",
            ) from error
        del scan.actions[key]


class _DashboardRequest(BaseHTTPRequestHandler):
    def setup(self) -> None:
        self.request.settimeout(10)
        super().setup()

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._respond("GET")

    def do_POST(self) -> None:
        self._respond("POST")

    def _respond(self, method: str) -> None:
        server = cast(DashboardServer, self.server)
        post_operations = {
            "/api/scan": server.scan,
            "/api/sso-login": server.sso_login,
            "/api/delete-permissions": server.delete_permissions,
            "/api/delete": server.delete,
            "/api/delete-batch": server.delete_batch,
        }
        try:
            if self.headers.get_all("Host") != [server.authority]:
                raise _RequestError(HTTPStatus.FORBIDDEN, "Invalid dashboard host.")
            if method == "GET" and self.path == "/":
                self._send(HTTPStatus.OK, server.html, "text/html; charset=utf-8")
                return

            self._authorize(server, method)
            if method == "GET" and self.path == "/api/profiles":
                result = server.profiles()
            elif method == "POST" and self.path in post_operations:
                data = self._read_json()
                if not server.lock.acquire(blocking=False):
                    raise _RequestError(
                        HTTPStatus.CONFLICT, "Wait for the current operation to finish."
                    )
                try:
                    result = post_operations[self.path](data)
                finally:
                    server.lock.release()
            else:
                raise _RequestError(HTTPStatus.NOT_FOUND, "Unknown dashboard endpoint.")
        except _RequestError as error:
            detail: dict[str, Any] = {"error": str(error)}
            if error.requires_scan:
                detail["requires_scan"] = True
            if error.diagnostic is not None:
                detail["diagnostic"] = error.diagnostic
            if error.sso_profile is not None:
                detail["sso_profile"] = error.sso_profile
            self._send_json(error.status, detail)
        except (InventoryError, ValueError) as error:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except AWS_ERRORS as error:
            self._send_json(
                HTTPStatus.BAD_GATEWAY, {"error": _aws_error_message(method, error)}
            )
        else:
            self._send_json(HTTPStatus.OK, result)

    def _authorize(self, server: DashboardServer, method: str) -> None:
        token = self.headers.get(_TOKEN_HEADER, "")
        origins = self.headers.get_all("Origin")
        if (
            not token.isascii()
            or not compare_digest(token, server.token)
            or (method == "POST" and origins != [server.url])
            or (origins is not None and origins != [server.url])
        ):
            raise _RequestError(
                HTTPStatus.FORBIDDEN, "Open the local dashboard to make this request."
            )

    def _read_json(self) -> dict[str, Any]:
        length = self.headers.get("Content-Length", "")
        if (
            self.headers.get_content_type() != "application/json"
            or self.headers.get("Transfer-Encoding") is not None
            or not length.isascii()
            or not length.isdecimal()
            or len(length) > 5
            or not 0 < int(length) <= _MAX_BODY
        ):
            raise _RequestError(
                HTTPStatus.BAD_REQUEST, "Expected a small JSON request body."
            )
        try:
            data = json.loads(self.rfile.read(int(length)))
        except (TimeoutError, UnicodeError, ValueError, RecursionError) as error:
            raise _RequestError(
                HTTPStatus.BAD_REQUEST, "Invalid JSON request body."
            ) from error
        if not isinstance(data, dict):
            raise _RequestError(HTTPStatus.BAD_REQUEST, "Expected a JSON object.")
        return data

    def _send_json(self, status: HTTPStatus, value: dict[str, Any]) -> None:
        self._send(status, json.dumps(value), "application/json; charset=utf-8")

    def _send(self, status: HTTPStatus, value: str, content_type: str) -> None:
        body = value.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
            )
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


def create_server(
    scan_options: dict[str, Any],
    *,
    preferred_profile: str | None = None,
    port: int = 0,
) -> DashboardServer:
    """Create a dashboard server bound only to the local machine."""
    return DashboardServer(scan_options, preferred_profile, port)


def serve_dashboard(
    scan_options: dict[str, Any],
    *,
    preferred_profile: str | None,
    port: int,
    open_browser: bool,
) -> None:
    """Open the dashboard and serve requests until interrupted."""
    with create_server(
        scan_options, preferred_profile=preferred_profile, port=port
    ) as server:
        print(f"AWS inventory dashboard at {server.url}", file=sys.stderr, flush=True)
        if open_browser:
            webbrowser.open(server.url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
