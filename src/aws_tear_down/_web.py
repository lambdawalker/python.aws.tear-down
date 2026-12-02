"""Serve the inventory dashboard on the loopback interface."""

import json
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
from botocore.session import get_session

from ._delete import DeleteAction, DeletionBlocked, deletion_action
from ._report import render_html
from ._scan import AWS_ERRORS, aws_issue, client
from .inventory import InventoryError, list_resources

_LOOPBACK = "127.0.0.1"
_TOKEN_HEADER = "X-AWS-Inventory-Token"
_MAX_BODY = 16_384


@dataclass
class _Scan:
    id: str
    session: boto3.Session
    account_id: str
    partition: str
    home_region: str
    actions: dict[str, DeleteAction]


class _RequestError(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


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
        profile = data.get("profile")
        if set(data) != {"profile"} or (
            profile is not None and (not isinstance(profile, str) or not profile)
        ):
            raise _RequestError(HTTPStatus.BAD_REQUEST, "Choose an AWS profile.")

        self.active = None
        sdk_session = get_session()
        sdk_session.set_config_variable("ignore_configured_endpoint_urls", True)
        session = boto3.Session(profile_name=profile, botocore_session=sdk_session)
        inventory = list_resources(session=session, **self.scan_options)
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

    def delete(self, data: dict[str, Any]) -> dict[str, str]:
        if set(data) != {"scan_id", "resource_id", "confirmation"} or any(
            not isinstance(value, str) for value in data.values()
        ):
            raise _RequestError(HTTPStatus.BAD_REQUEST, "Invalid deletion request.")

        scan = self.active
        if scan is None or data["scan_id"] != scan.id:
            raise _RequestError(
                HTTPStatus.CONFLICT, "Scan again to select a current resource."
            )
        key = data["resource_id"]
        action = scan.actions.get(key)
        if action is None:
            raise _RequestError(
                HTTPStatus.CONFLICT,
                "This resource is unavailable for deletion. Scan again.",
            )
        if data["confirmation"] != action.confirmation:
            raise _RequestError(
                HTTPStatus.BAD_REQUEST, "The confirmation does not match the resource."
            )

        identity = client(scan.session, "sts", scan.home_region).get_caller_identity()
        if identity.get("Account") != scan.account_id or identity.get("Arn", "").split(
            ":", 2
        )[:2] != ["arn", scan.partition]:
            self.active = None
            raise _RequestError(
                HTTPStatus.CONFLICT,
                "The AWS account changed. Scan again before deleting.",
            )

        try:
            action.execute(scan.session)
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
            raise _RequestError(
                HTTPStatus.CONFLICT,
                "Could not verify the AWS deletion response. Scan again to check the resource.",
            ) from error
        del scan.actions[key]
        return {"message": "Scan again to check the resource."}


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
        try:
            if self.headers.get_all("Host") != [server.authority]:
                raise _RequestError(HTTPStatus.FORBIDDEN, "Invalid dashboard host.")
            if method == "GET" and self.path == "/":
                self._send(HTTPStatus.OK, server.html, "text/html; charset=utf-8")
                return

            self._authorize(server, method)
            if method == "GET" and self.path == "/api/profiles":
                result = server.profiles()
            elif method == "POST" and self.path in {"/api/scan", "/api/delete"}:
                data = self._read_json()
                if not server.lock.acquire(blocking=False):
                    raise _RequestError(
                        HTTPStatus.CONFLICT, "Wait for the current operation to finish."
                    )
                try:
                    operation = (
                        server.scan if self.path == "/api/scan" else server.delete
                    )
                    result = operation(data)
                finally:
                    server.lock.release()
            else:
                raise _RequestError(HTTPStatus.NOT_FOUND, "Unknown dashboard endpoint.")
        except _RequestError as error:
            self._send_json(error.status, {"error": str(error)})
        except (InventoryError, ValueError) as error:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except AWS_ERRORS as error:
            issue = aws_issue("dashboard", None, method, error)
            # Do not respond with raw request data from SDK transport errors.
            message = (
                issue.message
                if isinstance(error, ClientError)
                else "Check your AWS profile and credentials."
            )
            self._send_json(
                HTTPStatus.BAD_GATEWAY, {"error": f"{issue.code}. {message}"}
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
