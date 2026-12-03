#!/bin/sh
set -eu

project_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
exec uv run --locked --project "$project_dir" aws-inventory --web "$@"
