#!/usr/bin/env bash
# Builds the instance bundle (task 12.1): a tar.gz with a standalone CPython 3.14, the pinned wheels of
# aws/src/requirements.txt, the calculator_core and calculator_aws packages and the aws/instance assets.
#
# Usage: aws/scripts/build_bundle.sh <dev|prod> [commit]
#   Run it on Linux arm64 (the interpreter and the wheels are aarch64). The commit defaults to HEAD.
#   Prints, on standard output, the three lines the workflow reads:
#     BUNDLE_KEY=over-engineered-simple-calculator-instance-version/<env>/<commit>.tar.gz
#     BUNDLE_SHA256=<sha-256 of the archive>
#     BUNDLE_FILE=<path of the archive>
#   Progress and errors go to standard error. Optional variables: see aws/scripts/.env.example.
#
# The archive is reproducible: sorted entries, fixed owner and times (commit time), gzip without a name,
# bytecode compiled with hash-based invalidation. Nothing secret is read or written.

set -euo pipefail

# Pinned interpreter: python-build-standalone release 20261110, CPython 3.14.10, Linux arm64 (glibc),
# "install_only_stripped" flavour. The SHA-256 is the one published in the release asset SHA256SUMS
# (also recomputed on a downloaded copy on 2026-11-16). Changing the interpreter means changing both lines.
readonly PYTHON_STANDALONE_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261110/cpython-3.14.10%2B20261110-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz"
readonly PYTHON_STANDALONE_SHA256="38fd50f07170adc29d481913d1c30b17ecb538fbe290315fe1f83d84fdd5b694"
readonly KEY_PREFIX="over-engineered-simple-calculator-instance-version"

log() { printf 'build_bundle: %s\n' "$*" >&2; }
die() { log "error: $*"; exit 1; }

env_name="${1:-}"
case "$env_name" in
  dev | prod) ;;
  *) die "usage: build_bundle.sh <dev|prod> [commit]" ;;
esac

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$script_dir/../.." && pwd)"

commit="${2:-$(git -C "$repo_root" rev-parse HEAD)}"
[[ "$commit" =~ ^[0-9a-f]{40}$ ]] || die "the commit must be 40 lowercase hexadecimal characters"

dry_run="${BUNDLE_DRY_RUN:-0}"
if [[ "$dry_run" != "1" ]]; then
  [[ "$(uname -s)" == "Linux" && "$(uname -m)" == "aarch64" ]] || die "run on Linux arm64 (set BUNDLE_DRY_RUN=1 elsewhere to check the packaging steps only)"
fi

epoch="${SOURCE_DATE_EPOCH:-$(git -C "$repo_root" log -1 --format=%ct "$commit" 2>/dev/null || true)}"
[[ "$epoch" =~ ^[0-9]+$ ]] || die "cannot determine the commit time; set SOURCE_DATE_EPOCH"

output_dir="${BUNDLE_OUTPUT_DIR:-$repo_root/build}"
mkdir -p "$output_dir"
work="$(mktemp -d "${BUNDLE_WORK_DIR:-${TMPDIR:-/tmp}}/bundle.XXXXXX")"
cleanup() { rm -rf "$work"; }
trap cleanup EXIT

stage="$work/stage"
mkdir -p "$stage"

# 1. Interpreter: pinned URL, pinned SHA-256, refuse a mismatch before extracting.
cache_dir="${BUNDLE_CACHE_DIR:-$work}"
mkdir -p "$cache_dir"
python_archive="$cache_dir/cpython-standalone-arm64.tar.gz"
if [[ ! -f "$python_archive" ]]; then
  log "downloading the pinned interpreter"
  curl --fail --location --silent --show-error --proto '=https' --tlsv1.2 --retry 3 \
    --output "$python_archive" "$PYTHON_STANDALONE_URL"
fi
actual_sha="$(sha256sum "$python_archive" | cut -d' ' -f1)"
[[ "$actual_sha" == "$PYTHON_STANDALONE_SHA256" ]] || die "interpreter archive SHA-256 mismatch"
tar -xzf "$python_archive" -C "$stage" --no-same-owner
[[ -x "$stage/python/bin/python3" ]] || die "the interpreter archive has no python/bin/python3"

# 2. Wheels (hash-checked, wheels only, no dependency resolution) next to the interpreter.
python_bin="$stage/python/bin/python3"
if [[ "$dry_run" == "1" ]]; then
  log "dry run: skipping wheel installation, bytecode compilation and the import check (they run the arm64 interpreter)"
  mkdir -p "$stage/site-packages"
else
  "$python_bin" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 14) else 1)' || die "the interpreter is not Python 3.14"
  log "installing the pinned wheels"
  "$python_bin" -m pip install --quiet --no-cache-dir --disable-pip-version-check --no-input \
    --require-hashes --only-binary=:all: --no-deps --no-compile \
    --target "$stage/site-packages" -r "$repo_root/aws/src/requirements.txt"
  rm -rf "$stage/site-packages/bin"
fi

# 3. Application packages and instance assets (no tests, no bytecode caches).
mkdir -p "$stage/app" "$stage/instance"
cp -R "$repo_root/core/calculator_core/src/calculator_core" "$stage/app/calculator_core"
cp -R "$repo_root/aws/src/calculator_aws" "$stage/app/calculator_aws"
cp -R "$repo_root/aws/instance/." "$stage/instance/"
printf '%s\n' "$commit" > "$stage/COMMIT"
find "$stage/app" "$stage/instance" \( -name '__pycache__' -o -name '*.pyc' \) -prune -exec rm -rf {} +

# 4. Bytecode with hash-based invalidation (deterministic, never revalidated; the tree is read-only on the instance).
if [[ "$dry_run" != "1" ]]; then
  "$python_bin" -m compileall -q -j 1 --invalidation-mode unchecked-hash -d /opt/calc/site-packages "$stage/site-packages"
  "$python_bin" -m compileall -q -j 1 --invalidation-mode unchecked-hash -d /opt/calc/app "$stage/app"
fi

# 5. Normalise modes and times, then archive in sorted order.
chmod -R u+rwX,go+rX,go-w "$stage"
# Modes of our own files do not depend on the file system of the checkout.
find "$stage/app" "$stage/instance" -type f -exec chmod 0644 {} +
find "$stage/instance" -name '*.sh' -exec chmod 0755 {} +
find "$stage" -exec touch -h -d "@$epoch" {} +

archive="$output_dir/$commit.tar.gz"
tar --create --file - --format=gnu --sort=name --mtime="@$epoch" --owner=0 --group=0 --numeric-owner \
  -C "$stage" COMMIT app instance python site-packages | gzip -n -9 > "$archive"
bundle_sha="$(sha256sum "$archive" | cut -d' ' -f1)"
tar --list --verbose --gzip --file "$archive" > "$output_dir/$commit.contents.txt"

# 6. The extracted interpreter must report Python 3.14 and import the entry-point package.
if [[ "$dry_run" != "1" ]]; then
  PYTHONPATH="$stage/site-packages:$stage/app" "$python_bin" -c \
    'import sys, calculator_aws.entrypoints; print("python", ".".join(map(str, sys.version_info[:3])))' >&2
fi

log "archive written to $archive"
printf 'BUNDLE_KEY=%s/%s/%s.tar.gz\n' "$KEY_PREFIX" "$env_name" "$commit"
printf 'BUNDLE_SHA256=%s\n' "$bundle_sha"
printf 'BUNDLE_FILE=%s\n' "$archive"
