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
    parser.add_argument(
        "--html",
        type=Path,
        metavar="PATH",
        help="Also save a standalone HTML inventory report to this path.",
    )

    options = vars(parser.parse_args(argv))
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
