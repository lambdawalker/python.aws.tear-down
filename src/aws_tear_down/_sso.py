"""Local AWS CLI sign-in for expired IAM Identity Center credentials."""

import os
import shutil
import subprocess

from botocore.exceptions import (
    SSOTokenLoadError,
    TokenRetrievalError,
    UnauthorizedSSOTokenError,
)
from botocore.session import Session


def is_sso_token_error(error: BaseException) -> bool:
    if isinstance(error, TokenRetrievalError):
        return error.kwargs.get("provider") == "sso"
    return isinstance(error, (SSOTokenLoadError, UnauthorizedSSOTokenError))


def sso_profile(session: Session, profile: str | None) -> str | None:
    """Find the configured Identity Center profile supplying AWS credentials."""
    current = profile or session.get_config_variable("profile") or "default"
    profiles = session.full_config.get("profiles", {})
    visited = set()
    while current and current not in visited:
        visited.add(current)
        config = profiles.get(current, {})
        if config.get("role_arn") and config.get("source_profile"):
            current = config["source_profile"]
            continue
        if config.get("sso_session") or (
            config.get("sso_start_url") and config.get("sso_region")
        ):
            return current
        break
    return None


def run_sso_login(profile: str) -> None:
    executable = shutil.which("aws.exe" if os.name == "nt" else "aws")
    if executable is None:
        raise FileNotFoundError("AWS CLI v2 was not found on PATH.")
    # Keep CLI output in the local terminal and let the CLI open the sign-in
    # browser. The HTTP response should never include authorization URLs.
    subprocess.run(
        [
            executable,
            "sso",
            "login",
            f"--profile={profile}",
            "--no-cli-pager",
            "--no-cli-auto-prompt",
        ],
        env={**os.environ, "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true"},
        stdin=subprocess.DEVNULL,
        timeout=300,
        check=True,
    )
