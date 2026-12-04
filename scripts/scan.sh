#!/usr/bin/env bash
# Scanners besides gitleaks (scripts/gitleaks.sh).
#   scripts/scan.sh lint      actionlint, zizmor (offline), hadolint, shellcheck on every workflow, Dockerfile and shell script (make check)
#   scripts/scan.sh staged    trufflehog on the staged files; the linters when workflows or Dockerfiles are staged (pre-commit)
#   scripts/scan.sh history   trufflehog over every commit (make leaks)
#   scripts/scan.sh audit     pip-audit on uv.lock of / and infra/, npm audit on package-lock.json of infra/ and web/ (make audit; network)
# trufflehog fails on verified and unknown results (unknown: verification could not finish,
# e.g. offline).
set -euo pipefail
root=$(git rev-parse --show-toplevel)
cd "$root"
tool="$root/scripts/tool.sh"
TRUFFLEHOG=('--results=verified,unknown' --fail --no-update --no-color)

actionlint() {
	echo "+ actionlint" >&2
	"$tool" actionlint -no-color
}
zizmor() {
	echo "+ zizmor --offline" >&2
	"$tool" zizmor --offline --no-progress --color=never .github
}
hadolint() {
	echo "+ hadolint docker/*.Dockerfile" >&2
	"$tool" hadolint --no-color docker/*.Dockerfile
}

shellcheck() {
	echo "+ shellcheck scripts/*.sh docker/*.sh .githooks/*" >&2
	"$tool" shellcheck -x scripts/*.sh docker/*.sh .githooks/*
}

staged() {
	local status=0 tmp
	tmp=$(mktemp -d)
	trap 'rm -rf "$tmp"' RETURN
	# The staged content (not the working tree) of every added or changed file.
	git diff --cached --name-only -z --diff-filter=ACMR | git checkout-index --stdin -z --prefix="$tmp/"
	if [[ -n "$(ls -A "$tmp")" ]]; then
		"$tool" --mount "$tmp" trufflehog filesystem "${TRUFFLEHOG[@]}" "$tmp" || status=1
	fi
	local files
	files=$(git diff --cached --name-only --diff-filter=ACMR)
	if grep -q '^\.github/' <<<"$files"; then
		actionlint || status=1
		zizmor || status=1
	fi
	if grep -qi 'dockerfile$' <<<"$files"; then
		hadolint || status=1
	fi
	return "$status"
}

# GHSA-mf5v-w3w3-f6cg: opentelemetry-api 1.45.1, pinned by aws-opentelemetry-distro 0.22.0.
# Not reachable: HTTP header values hold no newline; no trace context is read from a JSON body.
AUDIT_IGNORED=(--ignore-vuln GHSA-mf5v-w3w3-f6cg)

audit() {
	local status=0 dir req
	for dir in . infra; do
		echo "+ pip-audit ($dir/uv.lock)" >&2
		req=$(mktemp)
		(cd "$dir" && uv export --frozen --no-emit-project --quiet --format requirements-txt -o "$req")
		pip-audit --strict --disable-pip --require-hashes --progress-spinner off "${AUDIT_IGNORED[@]}" \
			-r "$req" || status=1
		rm -f "$req"
	done
	# The lock file alone: no node_modules needed, and development packages count too (they
	# run in the build).
	for dir in infra web; do
		echo "+ npm audit ($dir/package-lock.json)" >&2
		(cd "$dir" && npm audit --package-lock-only --no-fund) || status=1
	done
	return "$status"
}

case "${1:-}" in
lint)
	s=0
	actionlint || s=1
	zizmor || s=1
	hadolint || s=1
	shellcheck || s=1
	exit "$s"
	;;
staged) staged ;;
history)
	echo "+ trufflehog git (every commit)" >&2
	"$tool" trufflehog git "${TRUFFLEHOG[@]}" file://.
	;;
audit) audit ;;
*)
	echo "usage: scripts/scan.sh lint | staged | history | audit" >&2
	exit 2
	;;
esac
