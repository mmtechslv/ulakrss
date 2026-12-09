"""Export UlakRSS's OpenAPI 3.1 specification to JSON for Dart/Flutter client generation.

Usage:
    uv run python scripts/export_openapi.py --output openapi.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ulakrss.main import create_app


def export_openapi(output_path: Path | None = None) -> dict[str, object]:
    """Generate the OpenAPI 3.1 schema dict and optionally write it to `output_path`."""
    app = create_app()
    schema = app.openapi()
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(schema, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return schema


def main() -> int:
    parser = argparse.ArgumentParser(description="Export UlakRSS OpenAPI 3.1 JSON schema.")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("openapi.json"),
        help="Destination path for the exported OpenAPI JSON file (default: openapi.json).",
    )
    args = parser.parse_args()
    schema = export_openapi(args.output)
    paths = schema.get("paths", {})
    count = len(paths) if isinstance(paths, dict) else 0
    print(f"Exported OpenAPI {schema.get('openapi')} ({count} paths) -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
