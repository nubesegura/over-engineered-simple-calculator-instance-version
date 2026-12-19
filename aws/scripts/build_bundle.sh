#!/usr/bin/env bash
# Builds the instance bundle (task 12.1, adapted by spec 004 task T2.1): a tar.gz with a standalone CPython 3.14
# (aarch64), the pinned wheels of aws/src/requirements.txt, the calculator_core and calculator_aws packages and
# the aws/instance assets.
#
# Usage: aws/scripts/build_bundle.sh <dev|prod> [commit]
#   Runs on any Linux (the deploy workflow uses the x86 ubuntu-latest runner): nothing of the target
#   architecture is executed. The interpreter is the pinned aarch64 archive (extracted, never run) and the
#   wheels are downloaded for aarch64 with `pip download --platform ... --only-binary=:all:`. A pinned
#   dependency without an aarch64 wheel for CPython 3.14 stops the build and is named. The commit defaults to HEAD.
#   Prints, on standard output, the three lines the deploy script reads:
#     BUNDLE_KEY=over-engineered-simple-calculator-instance-version/<env>/<commit>.tar.gz
#     BUNDLE_SHA256=<sha-256 of the archive>
#     BUNDLE_FILE=<path of the archive>
#   Progress and errors go to standard error. Optional variables: see aws/scripts/.env.example.
#
# The archive is reproducible: sorted entries, fixed owner and times (commit time), gzip without a name, no
# bytecode (the interpreter that would write it is aarch64 and must not be emulated, and bytecode from an
# interpreter of another patch level is refused by design). Nothing secret is read or written.

set -euo pipefail

# Pinned interpreter: python-build-standalone release 20261110, CPython 3.14.10, Linux aarch64 (glibc),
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

[[ "$(uname -s)" == "Linux" ]] || die "run on Linux (the archive uses GNU tar and sha256sum)"
export LC_ALL=C
host_python="${BUNDLE_PYTHON:-python3}"
"$host_python" -m pip --version > /dev/null 2>&1 || die "no pip for $host_python (set BUNDLE_PYTHON)"

epoch="${SOURCE_DATE_EPOCH:-$(git -C "$repo_root" log -1 --format=%ct "$commit" 2>/dev/null || true)}"
[[ "$epoch" =~ ^[0-9]+$ ]] || die "cannot determine the commit time; set SOURCE_DATE_EPOCH"

output_dir="${BUNDLE_OUTPUT_DIR:-$repo_root/build}"
mkdir -p "$output_dir"
work="$(mktemp -d "${BUNDLE_WORK_DIR:-${TMPDIR:-/tmp}}/bundle.XXXXXX")"
cleanup() { rm -rf "$work"; }
trap cleanup EXIT

stage="$work/stage"
mkdir -p "$stage"

# 1. Wheels for aarch64, fetched on this host: hash-checked, wheels only, no dependency resolution. The
#    pins target manylinux_2_28 (the lock was resolved for it); the older tags are accepted as well.
requirements="$repo_root/aws/src/requirements.txt"
target_args=(--implementation cp --python-version 3.14
  --platform manylinux_2_28_aarch64 --platform manylinux_2_17_aarch64 --platform manylinux2014_aarch64)
pip_common=(--quiet --disable-pip-version-check --no-input --require-hashes --only-binary=:all: --no-deps)
wheels="$work/wheels"
mkdir -p "$wheels"
log "downloading the pinned aarch64 wheels"
if ! "$host_python" -m pip download "${pip_common[@]}" "${target_args[@]}" --dest "$wheels" -r "$requirements" 2> "$work/pip.err"; then
  if grep -qi "do not match the hashes" "$work/pip.err"; then
    die "a downloaded wheel does not match its pinned SHA-256 in aws/src/requirements.txt"
  fi
  missing="$(grep -oE '(No matching distribution found for|Could not find a version that satisfies the requirement) [^ ]+' "$work/pip.err" | head -n 1 | awk '{print $NF}' || true)"
  if [[ -n "$missing" ]]; then
    die "no aarch64 wheel for CPython 3.14 (manylinux_2_28 or older) for the pin $missing: pick a release that publishes one"
  fi
  tail -n 5 "$work/pip.err" >&2
  die "pip download failed"
fi

# 2. Interpreter: pinned URL, pinned SHA-256, refuse a mismatch before extracting.
cache_dir="${BUNDLE_CACHE_DIR:-$work}"
mkdir -p "$cache_dir"
python_archive="$cache_dir/cpython-standalone-aarch64.tar.gz"
if [[ ! -f "$python_archive" ]]; then
  log "downloading the pinned interpreter"
  curl --fail --location --silent --show-error --proto '=https' --tlsv1.2 --retry 3 \
    --output "$python_archive" "$PYTHON_STANDALONE_URL"
fi
actual_sha="$(sha256sum "$python_archive" | cut -d' ' -f1)"
[[ "$actual_sha" == "$PYTHON_STANDALONE_SHA256" ]] || die "interpreter archive SHA-256 mismatch"
tar -xzf "$python_archive" -C "$stage" --no-same-owner
[[ -x "$stage/python/bin/python3" && -d "$stage/python/lib/python3.14" ]] || die "the interpreter archive is not a CPython 3.14 tree"


log "installing the pinned wheels"
"$host_python" -m pip install "${pip_common[@]}" "${target_args[@]}" --no-index --find-links "$wheels" --no-compile \
  --target "$stage/site-packages" -r "$requirements" 2> "$work/pip.err" || { tail -n 5 "$work/pip.err" >&2; die "pip install failed"; }
rm -rf "$stage/site-packages/bin"
pins="$(grep -cE '^[A-Za-z0-9_.-]+==' "$requirements")"
installed="$(find "$stage/site-packages" -maxdepth 1 -name '*.dist-info' | wc -l)"
[[ "$pins" == "$installed" ]] || die "expected $pins installed distributions, found $installed"

# 3. Application packages and instance assets (no tests, no bytecode caches).
mkdir -p "$stage/app" "$stage/instance"
cp -R "$repo_root/core/calculator_core/src/calculator_core" "$stage/app/calculator_core"
cp -R "$repo_root/aws/src/calculator_aws" "$stage/app/calculator_aws"
cp -R "$repo_root/aws/instance/." "$stage/instance/"
printf '%s\n' "$commit" > "$stage/COMMIT"
find "$stage/app" "$stage/instance" \( -name '__pycache__' -o -name '*.pyc' \) -prune -exec rm -rf {} +

# 4. No bytecode: see the header.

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

log "archive written to $archive"
printf 'BUNDLE_KEY=%s/%s/%s.tar.gz\n' "$KEY_PREFIX" "$env_name" "$commit"
printf 'BUNDLE_SHA256=%s\n' "$bundle_sha"
printf 'BUNDLE_FILE=%s\n' "$archive"
