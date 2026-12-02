"""Render a self-contained HTML inventory report."""

import json
import re
from importlib.resources import files
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .models import InventoryResult

_REPORT_MARKERS = re.compile(r"__INVENTORY_(?:CSS|JS|DATA)__")
_SCRIPT_ESCAPES = str.maketrans({"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"})


def render_html(inventory: InventoryResult | dict[str, Any] | None) -> str:
    """Embed inventory data and the bundled dashboard assets in one HTML page."""
    if isinstance(inventory, InventoryResult):
        inventory = inventory.to_dict()

    assets = files("aws_tear_down").joinpath("assets")
    html = assets.joinpath("report.html").read_text(encoding="utf-8")
    replacements = {
        "__INVENTORY_CSS__": assets.joinpath("report.css").read_text(encoding="utf-8"),
        "__INVENTORY_JS__": assets.joinpath("report.js").read_text(encoding="utf-8"),
        "__INVENTORY_DATA__": json.dumps(inventory, separators=(",", ":")).translate(
            _SCRIPT_ESCAPES
        ),
    }
    return _REPORT_MARKERS.sub(lambda match: replacements[match[0]], html)


def write_html(path: Path, inventory: dict[str, Any]) -> None:
    """Replace the destination after the complete report has been written."""
    html = render_html(inventory)
    output = NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False)
    temporary_path = Path(output.name)
    try:
        with output:
            output.write(html)
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)
