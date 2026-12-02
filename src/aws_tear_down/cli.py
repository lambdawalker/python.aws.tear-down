"""Terminal entry point for the read-only AWS inventory."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from ._report import write_html
from .inventory import InventoryError, list_resources


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="aws-inventory",
        description="List resources in one AWS account and write a JSON inventory.",
        argument_default=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--profile", dest="profile_name", help="AWS credentials profile."
    )
    parser.add_argument(
        "--region",
        dest="regions",
        action="append",
        help="Select a region to scan. Repeat to include more regions.",
    )
    parser.add_argument(
        "--home-region", help="Override the session region for account discovery."
    )
    parser.add_argument(
        "--expected-account-id",
        help="Require credentials for this 12-digit AWS account ID.",
    )
    parser.add_argument(
        "--source",
        dest="sources",
        action="append",
        choices=("native", "resource-explorer", "tagging", "config", "cloud-control"),
        help="Use the specified inventory source. Repeat to select multiple sources.",
    )
    parser.add_argument(
        "--explorer-view-arn", help="Use an existing AWS Resource Explorer view."
    )
    parser.add_argument(
        "--cloud-control-type",
        dest="cloud_control_types",
        action="append",
        metavar="AWS::SERVICE::TYPE",
        help="Include this AWS Cloud Control type. Repeat to include more types.",
    )
    parser.add_argument(
        "--max-workers", type=int, help="Maximum number of concurrent collectors."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--html",
        type=Path,
        metavar="PATH",
        help="Also save a standalone HTML inventory report to this path.",
    )

    mode.add_argument(
        "--web", action="store_true", help="Open the local interactive dashboard."
    )
    parser.add_argument(
        "--port", type=int, help="Local port for --web (default: automatic)."
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Print the --web URL without opening a browser.",
    )

    options = vars(parser.parse_args(argv))
    web = options.pop("web", False)
    port = options.pop("port", None)
    no_open = options.pop("no_open", False)
    if web:
        from ._web import serve_dashboard

        if port is not None and not 0 <= port <= 65535:
            parser.error("--port must be between 0 and 65535.")
        try:
            preferred_profile = options.pop("profile_name", None)
            serve_dashboard(
                options,
                preferred_profile=preferred_profile,
                port=port or 0,
                open_browser=not no_open,
            )
        except (OSError, OverflowError) as error:
            print(f"Could not start the dashboard. {error}", file=sys.stderr)
            return 1
        return 0
    if port is not None or no_open:
        parser.error("--port and --no-open require --web.")

    report_path = options.pop("html", None)
    if report_path is not None:
        try:
            report_path = report_path.expanduser().resolve()
            if not report_path.parent.is_dir():
                raise ValueError(
                    f"Report directory {report_path.parent} is unavailable."
                )
            if report_path.exists() and not report_path.is_file():
                raise ValueError(
                    f"Report destination {report_path} must be a regular file."
                )
        except (OSError, RuntimeError, ValueError) as error:
            print(f"Invalid HTML report path. {error}", file=sys.stderr)
            return 1

    try:
        inventory = list_resources(**options)
    except (InventoryError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1

    report = inventory.to_dict()
    json.dump(report, sys.stdout, indent=2)
    print()
    if report_path is not None:
        try:
            write_html(report_path, report)
        except OSError as error:
            print(
                f"Could not write HTML report to {report_path}. {error}",
                file=sys.stderr,
            )
            return 1
        print(f"HTML report written to {report_path}", file=sys.stderr)

    if inventory.partial:
        print(
            "Partial inventory. See the JSON report for coverage issues.",
            file=sys.stderr,
        )
        return 3
    return 0
