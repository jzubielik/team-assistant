#!/bin/bash
# Entry point of the tool runner. The dependency volumes belong to one image tag, and the tag
# hashes the lock files, so an empty volume means "this set of locked dependencies was never
# installed": install it once, leave a stamp, then run the requested command.
set -euo pipefail
stamp=/work/.venv/.runner-synced
if [[ ! -e $stamp ]]; then
	echo "==> runner: installing locked dependencies into the volumes (first run of this image tag)" >&2
	(cd /work && uv sync --locked --quiet) >&2
	(cd /work/infra && uv sync --locked --quiet) >&2
	(cd /work/infra && npm ci --no-audit --no-fund --silent) >&2
	(cd /work/web && npm ci --no-audit --no-fund --silent) >&2
	touch "$stamp"
fi
exec "$@"
