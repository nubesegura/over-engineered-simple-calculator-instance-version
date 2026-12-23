#!/usr/bin/env bash
# The ONLY place where the commands of the CI jobs are written. The workflows ci.yml and aws-ci.yml set up Python and
# call `bash scripts/ci_local.sh <job>`; the local run calls the same script, so both run the same commands. The
# deploy and destroy workflows, custom-rules-scan.yml and the generated security-scan.yml are not here.
#
# Usage: bash scripts/ci_local.sh [job ...]
#   jobs (same names as the workflow jobs): governance actionlint docs python cloudformation terraform scripts
#   no argument runs every job; every job runs even when an earlier one fails, a table closes the run and the exit
#   code is not zero when any job failed. Run it from anywhere: it changes to the repository root.
# Environment variables (all optional):
#   CI_ENV_DIR   folder of the tool environments (default: <repository>/.venv/ci, git-ignored)
#   CI_PYTHON    interpreter to create the environments with (default: python<PYTHON_VERSION> on PATH)
#   REPO_NAME    GitHub repository name for the repo-name checks (default: REPOSITORY_NAME of versions.env)
# Tool versions: scripts/ci/versions.env (not Python packages) and the requirements files and locks. Every tool
# environment is created here from those files (the locks with --require-hashes), never assumed to exist.
# Needs: Python at the pinned version, git, curl, jq, network for the pinned downloads; shellcheck is optional
# (actionlint and the shell script check use it when it is on PATH). The terraform job needs terraform and terragrunt
# on PATH (CI installs the pinned versions).
# No AWS credentials are used: they are removed from the environment of the jobs.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ALL_JOBS=(governance actionlint docs python cloudformation terraform scripts)
ENV_DIR="${CI_ENV_DIR:-$ROOT/.venv/ci}"
RUN_DIR=""
CFN_DIR=aws/cloudformation
TEMPLATES="$CFN_DIR/templates"
PARAMETERS="$CFN_DIR/parameters"
TF_DIR=aws/terraform

log() { printf '\n==> %s\n' "$*"; }
skip() { printf 'SKIPPED: %s\n' "$*"; }
fail() {
  printf '::error::%s\n' "$*" >&2
  exit 1
}

# Reads scripts/ci/versions.env as plain KEY=value lines (never sourced: a line that is not that shape is an error).
load_versions() {
  local line
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in '' | '#'*) continue ;; esac
    [[ "$line" =~ ^[A-Z][A-Z0-9_]*=[A-Za-z0-9._-]+$ ]] || fail "scripts/ci/versions.env: unexpected line: $line"
    export "${line?}"
  done < scripts/ci/versions.env
  : "${PYTHON_VERSION:?missing in scripts/ci/versions.env}"
  : "${ACTIONLINT_VERSION:?missing in scripts/ci/versions.env}"
  : "${ACTIONLINT_SHA256:?missing in scripts/ci/versions.env}"
  : "${TERRAFORM_VERSION:?missing in scripts/ci/versions.env}"
  : "${TERRAGRUNT_VERSION:?missing in scripts/ci/versions.env}"
  : "${REPOSITORY_NAME:?missing in scripts/ci/versions.env}"
}

# The jobs never see cloud or token credentials, and the SDKs are pointed at empty files.
clean_environment() {
  local name
  for name in $(compgen -e); do
    case "$name" in AWS_* | AZURE_* | ARM_* | GOOGLE_* | GH_TOKEN | GITHUB_TOKEN | SNYK_TOKEN) unset "$name" ;; esac
  done
  export AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_EC2_METADATA_DISABLED=true
  export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
}

# Prints the path of an interpreter whose version is exactly PYTHON_VERSION.
find_python() {
  local candidate path
  for candidate in "${CI_PYTHON:-}" "python${PYTHON_VERSION}" python3 python; do
    [ -n "$candidate" ] || continue
    path="$(command -v "$candidate" 2> /dev/null)" || continue
    if "$path" -c 'import sys; sys.exit(0 if "%d.%d" % sys.version_info[:2] == sys.argv[1] else 1)' \
      "$PYTHON_VERSION" 2> /dev/null; then
      printf '%s\n' "$path"
      return 0
    fi
  done
  fail "Python $PYTHON_VERSION not found (set CI_PYTHON to an interpreter of that version)"
}

# ensure_env <name> <file>... -- <pip install argument>... [++ <pip install argument>...]
# Creates $ENV_DIR/<name> and runs one `pip install` per group of arguments (groups are separated by ++). The
# environment is rebuilt from scratch whenever the interpreter, the arguments or the content of any listed file
# changed (a stamp holds their hash).
ensure_env() {
  local name="$1" dir stamp want have python
  shift
  local stamp_files=()
  while [ "$1" != "--" ]; do
    stamp_files+=("$1")
    shift
  done
  shift
  dir="$ENV_DIR/$name"
  python="$(find_python)"
  want="$({
    "$python" --version
    printf '%s\n' "$@"
    cat "${stamp_files[@]}"
  } | sha256sum | cut -d' ' -f1)"
  stamp="$dir/.stamp"
  have="$(cat "$stamp" 2> /dev/null || true)"
  if [ "$want" != "$have" ] || [ ! -x "$dir/bin/python" ]; then
    log "Create the '$name' environment ($("$python" --version))"
    rm -rf "$dir"
    mkdir -p "$ENV_DIR"
    "$python" -m venv "$dir"
    local group=()
    while [ "$#" -gt 0 ]; do
      if [ "$1" = "++" ]; then
        timeout 900 "$dir/bin/python" -m pip install --timeout 30 --retries 3 "${group[@]}"
        group=()
      else
        group+=("$1")
      fi
      shift
    done
    timeout 900 "$dir/bin/python" -m pip install --timeout 30 --retries 3 "${group[@]}"
    printf '%s\n' "$want" > "$stamp"
  fi
}

# Environment of the core package: hash-locked runtime pins, then the dev extra (same as the local setup).
env_core() {
  ensure_env core core/calculator_core/requirements.txt core/calculator_core/pyproject.toml -- \
    --require-hashes -r "$ROOT/core/calculator_core/requirements.txt" ++ -e "$ROOT/core/calculator_core[dev]"
}

# Environment of aws/src (not a package): hash-locked runtime pins, then the dev extra of its pyproject.toml
# installed as plain requirements. calculator_core is read from the repository through pythonpath and mypy_path.
env_aws() {
  mkdir -p "$ENV_DIR"
  "$(find_python)" - aws/src/pyproject.toml > "$ENV_DIR/aws-src-dev-requirements.txt" << 'PY'
import sys
import tomllib

with open(sys.argv[1], "rb") as handle:
    data = tomllib.load(handle)
print("\n".join(data["project"]["optional-dependencies"]["dev"]))
PY
  ensure_env aws aws/src/requirements.txt aws/src/pyproject.toml -- \
    --require-hashes -r "$ROOT/aws/src/requirements.txt" ++ -r "$ENV_DIR/aws-src-dev-requirements.txt"
}

# Environment of the diagram builders and their tests.
env_docs() {
  ensure_env docs scripts/requirements-dev.txt -- -r "$ROOT/scripts/requirements-dev.txt"
}

# Environment of the deploy scripts, their tests and the template tests.
env_dev() {
  ensure_env dev aws/scripts/requirements.txt aws/scripts/requirements-dev.txt -- \
    -r "$ROOT/aws/scripts/requirements-dev.txt"
}

# Environment of cfn-lint and the SAM CLI, hash-locked.
env_cfn() {
  ensure_env cfn aws/scripts/locks/requirements-cfn.txt -- \
    --require-hashes -r "$ROOT/aws/scripts/locks/requirements-cfn.txt"
}

# ---------------------------------------------------------------------------------------------------------------
# ci.yml

# Files of the working tree that are versioned or about to be (tracked, or untracked and not ignored).
versioned_files() { git ls-files -z --cached --others --exclude-standard; }

job_governance() {
  local expected="${REPO_NAME:-$REPOSITORY_NAME}" files unpinned risky failed=0 f n pattern hits

  log "[governance] The repo-name tag value equals the repository name"
  # The tag value is a literal in the IaC, so it must equal the repository name.
  versioned_files > "$RUN_DIR/versioned-files"
  "$(find_python)" - "$expected" "$RUN_DIR/versioned-files" << 'PY'
import re
import sys

expected, listing = sys.argv[1], sys.argv[2]
with open(listing, encoding="utf-8") as handle:
    files = handle.read().split("\0")
value = r"""["']?([^\s"',}]+)"""
patterns = [
    re.compile(r"""repo-name["']?\s*[:=]\s*""" + value),
    re.compile(r"""Key:\s*["']?repo-name["']?\s*\n\s*Value:\s*""" + value),
    re.compile(r""""Key"\s*:\s*"repo-name"\s*,\s*"Value"\s*:\s*""" + value),
]
failed = False
checked = 0
for name in filter(None, files):
    if not name.startswith("aws/"):
        continue
    try:
        with open(name, encoding="utf-8") as handle:
            text = handle.read()
    except (UnicodeDecodeError, OSError):
        continue
    for pattern in patterns:
        for match in pattern.finditer(text):
            found = match.group(1)
            if found.startswith(("!", "$", "{")):
                continue  # a reference, resolved at deploy time
            checked += 1
            if found != expected:
                line = text.count("\n", 0, match.start()) + 1
                print(f"::error file={name},line={line}::repo-name does not equal the repository name")
                failed = True
if failed:
    sys.exit(1)
print(f"repo-name literals checked: {checked}")
PY

  log "[governance] No stop-gap debug tracing in workflows or scripts"
  # Shell tracing (xtrace) prints expanded values to the log; it is forbidden everywhere.
  pattern='(^|[[:space:];&|(])set[[:space:]]+-[A-Za-z]*x|set[[:space:]]+-o[[:space:]]+xtrace|(^|[[:space:];&|(])(ba)?sh[[:space:]]+-[A-Za-z]*x[[:space:]]'
  files="$(versioned_files | tr '\0' '\n' | grep -E '^(\.github/|scripts/|aws/scripts/|aws/instance/)|\.sh$' | sort -u)"
  for f in $files; do
    [ -f "$f" ] || continue
    hits="$(grep -nIE "$pattern" "$f" | cut -d: -f1 || true)"
    if [ -n "$hits" ]; then
      for n in $hits; do echo "::error file=$f,line=$n::shell tracing is not allowed"; done
      failed=1
    fi
  done
  [ "$failed" -eq 0 ] || fail "shell tracing found"
  echo "No shell tracing found."

  log "[governance] No account id, full ARN or email address in versioned files"
  # Reports file and line only, never the matched text, so the log cannot leak the value.
  scan_pattern() {
    local label="$1" regex="$2" found
    found="$(versioned_files | xargs -0 grep -nIP --no-messages -- "$regex" | cut -d: -f1,2 || true)"
    if [ -n "$found" ]; then
      echo "$found" | while IFS=: read -r f n; do echo "::error file=$f,line=$n::$label pattern found"; done
      failed=1
    fi
  }
  # Allowed placeholders: the family fake account ids (the one of the AWS documentation and the other exact values
  # below), the tail of a UUID, and reserved example domains (RFC 2606: example.*, .invalid, .test).
  local fake='(?:123456789012|000000000000|999999999999|999988887777|555555555555|111122223333)'
  scan_pattern "account id" "(?<![0-9A-Za-z])(?<!-[0-9a-f]{4}-)(?!${fake}(?![0-9A-Za-z]))[0-9]{12}(?![0-9A-Za-z])"
  scan_pattern "full ARN" "arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:(?!${fake}:)[0-9]{12}:"
  scan_pattern "email address" '(?i)[a-z0-9._%+-]+@(?!example\.(com|org|net)\b)(?![a-z0-9.-]*\.(invalid|test|example)\b)[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}'
  [ "$failed" -eq 0 ] || fail "identifier pattern found"
  echo "No account id, ARN or email pattern found."

  log "[governance] Local working folders are not tracked"
  files="$( { git ls-files -- specs '*-related-docs/*'; git ls-files -ci --exclude-standard; } | sort -u)"
  if [ -n "$files" ]; then
    echo "$files" | while read -r f; do echo "::error file=$f::local working folder is tracked"; done
    fail "local working folder or ignored file is tracked"
  fi
  echo "No local working folder or ignored file is tracked."

  log "[governance] Every action is pinned by commit SHA and CI files keep the safe triggers"
  # Remote actions must use a 40-character commit SHA (local ./ actions are exempt).
  unpinned="$(grep -nE '^[[:space:]-]*uses:' .github/workflows/*.yml .github/actions/*/action.yml 2> /dev/null |
    grep -vE 'uses:[[:space:]]*\./' | grep -vE '@[0-9a-f]{40}([[:space:]]|$)' || true)"
  if [ -n "$unpinned" ]; then
    echo "$unpinned" | cut -d: -f1,2 | while IFS=: read -r f n; do echo "::error file=$f,line=$n::action is not pinned by a 40-character SHA"; done
    failed=1
  fi
  # CI workflows: no environment, no secrets, no risky triggers.
  risky="$(grep -nE '^[[:space:]]*(environment|secrets)[[:space:]]*:|[$][{][{][[:space:]]*secrets[.]|pull_request_targe[t]|workflow_ru[n][[:space:]]*:|id-toke[n]' \
    .github/workflows/ci.yml .github/workflows/aws-ci.yml || true)"
  if [ -n "$risky" ]; then
    echo "$risky" | cut -d: -f1,2 | while IFS=: read -r f n; do echo "::error file=$f,line=$n::not allowed in a CI workflow"; done
    failed=1
  fi
  [ "$failed" -eq 0 ] || fail "unpinned action or unsafe CI workflow"
  echo "Action pins and CI workflow rules verified."
}

job_actionlint() {
  local dir="$ENV_DIR/actionlint-$ACTIONLINT_VERSION"
  if [ ! -x "$dir/actionlint" ]; then
    log "[actionlint] Install actionlint $ACTIONLINT_VERSION (checksum verified)"
    bash scripts/ci/install_actionlint.sh "$ACTIONLINT_VERSION" "$ACTIONLINT_SHA256" "$dir"
  fi
  log "[actionlint] Lint .github/workflows"
  if ! command -v shellcheck > /dev/null 2>&1; then
    echo "shellcheck not found: the run: blocks are not shell-checked"
  fi
  timeout 300 "$dir/actionlint"
}

job_docs() {
  env_docs
  local bin="$ENV_DIR/docs/bin"
  log "[docs] Ruff (lint and format)"
  "$bin/ruff" check scripts
  "$bin/ruff" format --check scripts
  log "[docs] Pytest (diagram builders --check)"
  timeout 900 "$bin/pytest" scripts/tests
}

# ---------------------------------------------------------------------------------------------------------------
# aws-ci.yml

job_python() {
  env_core
  env_aws
  local project
  for project in core/calculator_core:core aws/src:aws; do
    (
      cd "${project%%:*}"
      local bin="$ENV_DIR/${project##*:}/bin"
      log "[python] ${project%%:*}: ruff check"
      "$bin/ruff" check .
      log "[python] ${project%%:*}: ruff format --check"
      "$bin/ruff" format --check .
      log "[python] ${project%%:*}: mypy (strict, configured in pyproject.toml)"
      timeout 600 "$bin/mypy"
      log "[python] ${project%%:*}: import-linter (layers)"
      timeout 300 "$bin/lint-imports"
      # Includes the contract tests (both path prefixes, error bodies) and the overall gate of 85 %.
      log "[python] ${project%%:*}: pytest (coverage gate 85 %)"
      timeout 900 "$bin/pytest"
      if [ "${project##*:}" = core ]; then
        # Domain and use cases are held to 100 % by the same coverage data.
        log "[python] core: coverage gate 100 % (domain and use cases)"
        "$bin/python" -m coverage report \
          --include="*/calculator_core/domain/*,*/calculator_core/application/use_cases/*" \
          --fail-under=100 --skip-covered
      fi
    )
  done
}

# Parameter files must tag repo-name with the name of this repository.
check_repo_name_tag() {
  local expected="${REPO_NAME:-$REPOSITORY_NAME}" file actual
  local files=()
  shopt -s nullglob
  files=("$PARAMETERS"/*.json)
  shopt -u nullglob
  command -v jq > /dev/null 2>&1 || fail "jq not found"
  for file in "${files[@]}"; do
    actual="$(jq -r '.Tags["repo-name"] // empty' "$file")"
    if [ "$actual" != "$expected" ]; then
      fail "$file: tag 'repo-name' does not match the repository name ($expected)"
    fi
  done
  echo "repo-name = $expected in ${#files[@]} parameter files"
}

# Dummy values for the offline template checks; they are exported only for that command.
with_dummy_credentials() {
  AWS_DEFAULT_REGION=us-east-2 AWS_REGION=us-east-2 AWS_ACCESS_KEY_ID=dummy AWS_SECRET_ACCESS_KEY=dummy "$@"
}

job_cloudformation() {
  env_cfn
  env_dev
  local cfn_bin="$ENV_DIR/cfn/bin" dev_bin="$ENV_DIR/dev/bin" template parameter_file config_env env
  local templates=() parameter_files=()
  shopt -s nullglob
  templates=("$TEMPLATES"/root-*.yaml "$TEMPLATES"/nested/*.yaml)
  parameter_files=("$PARAMETERS"/*.json)
  shopt -u nullglob
  [ "${#templates[@]}" -gt 0 ] || fail "no template in $TEMPLATES"
  [ "${#parameter_files[@]}" -gt 0 ] || fail "No parameter files found in $PARAMETERS"

  log "[cloudformation] cfn-lint (template defaults)"
  timeout 600 "$cfn_bin/cfn-lint" --regions us-east-2 -- "${templates[@]}"
  # The values of each parameter file (dev, prod) resolve the environment conditions of every template; a value the
  # file does not hold gets a placeholder (scripts/ci/cfn_lint_args.py).
  local lint_args=()
  for parameter_file in "${parameter_files[@]}"; do
    log "[cloudformation] cfn-lint (values of $(basename "$parameter_file"))"
    for template in "${templates[@]}"; do
      mapfile -t lint_args < <("$dev_bin/python" scripts/ci/cfn_lint_args.py "$template" "$parameter_file")
      timeout 600 "$cfn_bin/cfn-lint" --regions us-east-2 --parameters "${lint_args[@]}" -- "$template"
    done
  done

  log "[cloudformation] SAM validate (lint, offline, dummy credentials): every template"
  for template in "${templates[@]}"; do
    with_dummy_credentials timeout 300 "$cfn_bin/sam" validate --lint --region us-east-2 --template-file "$template"
  done
  log "[cloudformation] SAM validate (lint, offline, dummy credentials): the four samconfig environments"
  # The template paths of samconfig.toml are relative to aws/cloudformation.
  for config_env in dev dev-app prod prod-app; do
    (cd "$CFN_DIR" && with_dummy_credentials timeout 300 "$cfn_bin/sam" validate --lint --config-file samconfig.toml \
      --config-env "$config_env")
  done

  log "[cloudformation] Offline build (sam build of both roots, dev and prod)"
  export RUNNER_TEMP="${RUN_DIR:-$ENV_DIR}/runner"
  mkdir -p "$RUNNER_TEMP"
  for env in dev prod; do
    with_dummy_credentials env PATH="$cfn_bin:$PATH" timeout 900 "$dev_bin/python" aws/scripts/cfn_build.py --env "$env"
  done

  log "[cloudformation] Template tests"
  (cd aws/scripts && timeout 900 "$dev_bin/pytest" -o addopts="" tests/test_templates.py)

  log "[cloudformation] Parameter files tag repo-name with the repository name"
  check_repo_name_tag
}

job_terraform() {
  command -v terraform > /dev/null 2>&1 || fail "terraform not found (CI pins $TERRAFORM_VERSION)"
  command -v terragrunt > /dev/null 2>&1 || fail "terragrunt not found (CI pins $TERRAGRUNT_VERSION)"
  printf 'terraform: %s (CI pins %s)\n' "$(terraform version | head -n 1)" "$TERRAFORM_VERSION"
  printf 'terragrunt: %s (CI pins %s)\n' "$(terragrunt --version | head -n 1)" "$TERRAGRUNT_VERSION"

  log "[terraform] Format"
  terraform fmt -check -recursive "$TF_DIR"
  (cd "$TF_DIR/environments" && timeout 300 terragrunt hcl fmt --check)

  log "[terraform] Block sources pinned by tag and recorded commit"
  timeout 300 "$(find_python)" aws/scripts/block_pins.py

  log "[terraform] An empty state bucket name stops the run"
  (
    cd "$TF_DIR/environments/dev/network"
    if TG_STATE_BUCKET="" timeout 300 terragrunt render > "$RUN_DIR/render.log" 2>&1; then
      fail "the configuration was accepted without a state bucket name"
    fi
    grep -q 'TG_STATE_BUCKET is empty' "$RUN_DIR/render.log" || fail "unexpected error without a state bucket name"
    TG_STATE_BUCKET=placeholder-state timeout 300 terragrunt render > /dev/null
  )

  local component name work
  for component in "$TF_DIR"/components/*/; do
    name="$(basename "$component")"
    if ! compgen -G "${component}*.tf" > /dev/null; then
      log "[terraform] $name: no .tf files, skipped"
      continue
    fi
    work="$RUN_DIR/terraform/$name"
    mkdir -p "$work"
    # A clean copy, with the provider lock of the dev unit: the working tree stays untouched.
    tar -C "$component" --exclude=.terraform --exclude=.terraform.lock.hcl -cf - . | tar -C "$work" -xf -
    cp "$TF_DIR/environments/dev/$name/.terraform.lock.hcl" "$work/"
    log "[terraform] $name: init (no backend), validate, mocked tests"
    timeout 600 terraform -chdir="$work" init -backend=false -input=false -lockfile=readonly
    timeout 300 terraform -chdir="$work" validate
    timeout 600 terraform -chdir="$work" test
  done
}

job_scripts() {
  env_dev
  local bin="$ENV_DIR/dev/bin"
  (
    cd aws/scripts
    log "[scripts] aws/scripts: ruff (lint and format)"
    "$bin/ruff" check .
    "$bin/ruff" format --check .
    log "[scripts] aws/scripts: mypy (strict)"
    timeout 600 "$bin/mypy" .
    log "[scripts] aws/scripts: pytest (coverage >= 85 %, workflow lock tests included)"
    timeout 900 "$bin/pytest"
  )
  log "[scripts] Instance assets (agent files, units, bootstrap)"
  "$ENV_DIR/dev/bin/python" aws/scripts/check_instance_assets.py
  log "[scripts] Shell scripts (shellcheck)"
  if command -v shellcheck > /dev/null 2>&1; then
    local sh_files=()
    mapfile -d '' -t sh_files < <(versioned_files | grep -zE '\.sh$' || true)
    if [ "${#sh_files[@]}" -gt 0 ]; then
      # Warnings and errors fail; the info notes (for example SC2317 on a trap handler) do not.
      shellcheck --severity=warning "${sh_files[@]}"
    fi
  else
    skip "shellcheck not found: the shell scripts are not checked"
  fi
}

# ---------------------------------------------------------------------------------------------------------------

usage() { sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; }

main() {
  local jobs=() job name fn rc started logfile status
  local names=() statuses=() seconds=() failed=0
  for job in "$@"; do
    case "$job" in
      -h | --help)
        usage
        return 0
        ;;
    esac
    [[ " ${ALL_JOBS[*]} " == *" $job "* ]] || fail "Unknown job '$job' (${ALL_JOBS[*]})"
    jobs+=("$job")
  done
  [ "${#jobs[@]}" -gt 0 ] || jobs=("${ALL_JOBS[@]}")

  load_versions
  clean_environment
  RUN_DIR="$(mktemp -d)"
  trap 'rm -rf "$RUN_DIR"' EXIT

  for name in "${jobs[@]}"; do
    fn="job_${name}"
    logfile="$RUN_DIR/$name.log"
    log "JOB $name"
    started=$SECONDS
    set +e
    (
      set -euo pipefail
      "$fn"
    ) 2>&1 | tee "$logfile"
    rc=${PIPESTATUS[0]}
    set -e
    if [ "$rc" -ne 0 ]; then
      status="FAILED (exit $rc)"
      failed=$((failed + 1))
    elif grep -q '^SKIPPED: ' "$logfile"; then
      status="PASSED (some steps skipped)"
    else
      status="PASSED"
    fi
    names+=("$name")
    statuses+=("$status")
    seconds+=("$((SECONDS - started))")
  done

  printf '\n==> Result\n'
  local index
  for index in "${!names[@]}"; do
    printf '    %-14s %-30s %5ss\n' "${names[$index]}" "${statuses[$index]}" "${seconds[$index]}"
  done
  grep -h '^SKIPPED: ' "$RUN_DIR"/*.log 2> /dev/null | sed 's/^/    /' || true
  printf '    failed %d of %d\n' "$failed" "${#names[@]}"
  [ "$failed" -eq 0 ]
}

# Sourced (by the tests of the single checks) the script only defines its functions.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
