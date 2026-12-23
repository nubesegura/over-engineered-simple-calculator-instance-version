#!/usr/bin/env bash
# Dry run of the user data (CloudFormation and Terraform) and bootstrap.sh with stubbed commands (task 12.2).
#
# Usage: aws/scripts/dryrun_bootstrap.sh            (Linux; any architecture)
# Each case runs in its own mount namespace (unshare, as the mapped root user when not root) where /etc,
# /opt, /run, /var/log and /var/tmp are private writable trees (/etc starts as a copy), so nothing on the host changes. The
# commands aws, cfn-signal, curl, dnf, systemctl, useradd, chown, swapon (no swap, as on the image) and install (owner options dropped) are
# stubs that log their arguments; openssl, mount, stat and sha256sum are the real ones.
# Cases: a SHA-256 mismatch aborts before extraction; an unhealthy target and a failing local health check
# send the failure signal; a healthy target sends the success signal; a failed signal call is ignored;
# the key stays on tmpfs with mode 0600 and never reaches the logs; prod and dev environment files differ.
# The hook-* cases use the launch hook mode: CONTINUE after the local check without asking for the target, ABANDON on a
# failed local check or a bad bundle, and a failed hook call is tried three times and ignored.

# shellcheck disable=SC2016  # the stub bodies are written with single quotes on purpose
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$script_dir/../.." && pwd)"
cases=(mismatch healthy unhealthy local-unhealthy signal-failure-ignored prod
  hook-healthy hook-local-unhealthy hook-mismatch hook-signal-failure-ignored)

if [[ "${1:-}" != "--inner" ]]; then
  failures=0
  for name in "${cases[@]}"; do
    if [[ "$(id -u)" -eq 0 ]]; then
      unshare --mount "$0" --inner "$name" || failures=$((failures + 1))
    else
      unshare --map-root-user --mount "$0" --inner "$name" || failures=$((failures + 1))
    fi
  done
  if [[ "$failures" -ne 0 ]]; then
    echo "dryrun_bootstrap: $failures case(s) failed"
    exit 1
  fi
  echo "dryrun_bootstrap: all ${#cases[@]} cases passed"
  exit 0
fi

case_name="$2"
sandbox="$(mktemp -d)"
mkdir -p "$sandbox/bin" "$sandbox/etc-copy" "$sandbox/src"

# Private writable trees.
mount -t tmpfs tmpfs /opt
mount -t tmpfs tmpfs /run
mount -t tmpfs tmpfs /var/log
mount -t tmpfs tmpfs /var/tmp
cp -RL /etc/. "$sandbox/etc-copy/" 2> /dev/null || true
mount -t tmpfs tmpfs /etc
cp -R "$sandbox/etc-copy/." /etc/ 2> /dev/null || true
mkdir -p /opt/aws/amazon-cloudwatch-agent/bin /opt/aws/amazon-cloudwatch-agent/etc

stub() { # stub <name> <body>
  printf '#!/bin/bash\n%s\n' "$2" > "$sandbox/bin/$1"
  chmod +x "$sandbox/bin/$1"
}
stub aws 'echo "aws $*" >> "$STUB_LOG"
case "$1 $2" in
  "s3 cp") cp "$STUB_BUNDLE" "$4" ;;
  "elbv2 describe-target-health") cat "$STUB_TARGET_STATE" ;;
  "autoscaling complete-lifecycle-action") [[ "${STUB_SIGNAL_FAIL:-0}" == 1 ]] && exit 1; exit 0 ;;
esac'
stub cfn-signal 'echo "cfn-signal $*" >> "$STUB_LOG"; [[ "${STUB_SIGNAL_FAIL:-0}" == 1 ]] && exit 1; exit 0'
stub dnf 'echo "dnf $*" >> "$STUB_LOG"'
stub systemctl 'echo "systemctl $*" >> "$STUB_LOG"'
stub useradd 'echo "useradd $*" >> "$STUB_LOG"'
stub swapon 'exit 0'
stub swapoff 'echo "swapoff $*" >> "$STUB_LOG"'
stub chown 'echo "chown $*" >> "$STUB_LOG"'
stub install 'args=(); while (($#)); do case "$1" in -o | -g) shift 2 ;; *) args+=("$1"); shift ;; esac; done; exec /usr/bin/install "${args[@]}"'
stub curl 'case "$*" in
  *latest/api/token*) echo token ;;
  *meta-data/instance-id*) echo i-0stub ;;
  *127.0.0.1:8443*) printf "%s" "$STUB_HEALTH_CODE" ;;
  *) exit 22 ;;
esac'
printf '#!/bin/bash\necho "agent-ctl $*" >> "$STUB_LOG"\n' > /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl
chmod +x /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl

# A bundle with the real instance assets.
cp -R "$repo_root/aws/instance/." "$sandbox/src/"
printf 'dryrun\n' > "$sandbox/src/COMMIT"
chmod +x "$sandbox/src/bootstrap.sh"
mkdir -p "$sandbox/src-root"
mv "$sandbox/src" "$sandbox/src-root/instance"
mv "$sandbox/src-root/instance/COMMIT" "$sandbox/src-root/COMMIT"
tar -czf "$sandbox/bundle.tar.gz" -C "$sandbox/src-root" COMMIT instance
bundle_sha="$(sha256sum "$sandbox/bundle.tar.gz" | cut -d' ' -f1)"

env_type="dev"
health_code="200"
target_state="healthy"
signal_fail="0"
case "$case_name" in
  mismatch | hook-mismatch) bundle_sha="$(printf '0%.0s' {1..64})" ;;
  unhealthy) target_state="unhealthy" ;;
  local-unhealthy | hook-local-unhealthy) health_code="503" ;;
  signal-failure-ignored | hook-signal-failure-ignored) signal_fail="1" ;;
  prod) env_type="prod" ;;
esac

# Render the placeholders of the user data the way the template would.
user_data="$repo_root/aws/instance/user-data.sh"
[[ "$case_name" != hook-* ]] || user_data="$repo_root/aws/terraform/components/compute/user-data.sh.tftpl"
rendered="$(cat "$user_data")"
fill() { rendered="${rendered//"\${$1}"/$2}"; }
# Terraform names.
fill artifacts_bucket_name test-bucket
fill bundle_key "over-engineered-simple-calculator-instance-version/$env_type/dryrun.tar.gz"
fill bundle_sha256 "$bundle_sha"
fill env_type "$env_type"
fill allowed_origin "https://app.example.invalid"
fill cognito_user_pool_id us-east-2_Example
fill cognito_app_client_id abcdefghijklmnopqrstuvwxyz
fill aws_region us-east-2
fill history_table_name table-example
fill history_index_name index-example
fill event_bus_name bus-example
fill history_queue_url https://sqs.example.invalid/queue-example
fill auto_scaling_group_name asg-example
fill drain_hook_name hook-example
fill launch_hook_name launch-hook-example
# CloudFormation names.
fill ArtifactsBucketName test-bucket
fill BundleKey "over-engineered-simple-calculator-instance-version/$env_type/dryrun.tar.gz"
fill BundleSha256 "$bundle_sha"
fill EnvType "$env_type"
fill AllowedOrigin "https://app.example.invalid"
fill CognitoUserPoolId us-east-2_Example
fill CognitoAppClientId abcdefghijklmnopqrstuvwxyz
fill AWS::Region us-east-2
fill HistoryTableName table-example
fill HistoryIndexName index-example
fill EventBusName bus-example
fill HistoryQueueUrl https://sqs.example.invalid/queue-example
fill AutoScalingGroupName asg-example
fill LifecycleHookName hook-example
fill TargetGroupArn target-group-example
fill AWS::StackName stack-example
printf '%s\n' "$rendered" > "$sandbox/user-data.rendered.sh"

export STUB_LOG="$sandbox/calls.log" STUB_BUNDLE="$sandbox/bundle.tar.gz" STUB_TARGET_STATE="$sandbox/target-state"
export STUB_HEALTH_CODE="$health_code" STUB_SIGNAL_FAIL="$signal_fail"
export LOCAL_HEALTH_TIMEOUT=2 LOCAL_POLL_INTERVAL=1 TARGET_POLL_TIMEOUT=3 TARGET_POLL_INTERVAL=1
export SIGNAL_RETRY_INTERVAL=0
printf '%s\n' "$target_state" > "$STUB_TARGET_STATE"
: > "$STUB_LOG"
export PATH="$sandbox/bin:$PATH"

status=0
bash "$sandbox/user-data.rendered.sh" > "$sandbox/out.log" 2>&1 || status=$?

problems=0
expect() { # expect <description> <command...>
  local description="$1"
  shift
  if "$@" > /dev/null 2>&1; then
    echo "  ok   $description"
  else
    echo "  FAIL $description"
    problems=$((problems + 1))
  fi
}
calls() { grep -q -- "$1" "$STUB_LOG"; }
no_calls() { ! grep -q -- "$1" "$STUB_LOG"; }
mode_is() { [[ "$(stat -c %a "$2")" == "$1" ]]; }

echo "case $case_name (exit status $status)"
case "$case_name" in
  mismatch)
    expect "exits with an error" test "$status" -ne 0
    expect "nothing was extracted" test ! -e /opt/calc/instance
    expect "the stack is told about the failure" calls "signal-resource .*--status FAILURE"
    expect "no package was installed" no_calls "^dnf "
    ;;
  healthy | prod | signal-failure-ignored)
    expect "exits with success" test "$status" -eq 0
    expect "the success signal was sent" calls "cfn-signal --success true --stack stack-example --resource AutoScalingGroup"
    expect "no failure signal" no_calls "cfn-signal --success false"
    expect "the target of this instance was asked for" calls "describe-target-health .*Id=i-0stub"
    expect "the units were started" calls "systemctl enable --now calc-worker.service calc-api.service"
    expect "the agent configuration of the environment is used" grep -q "agent-$env_type.json\|calc-agent.json" "$STUB_LOG"
    expect "the key is on tmpfs" test "$(stat -f -c %T /run/calc-tls)" = tmpfs
    expect "the key has mode 0600" mode_is 600 /run/calc-tls/server.key
    expect "the environment file has mode 0600" mode_is 600 /etc/calc/calc.env
    expect "the key never reaches the logs" bash -c "! grep -rq 'PRIVATE KEY' /var/log/calc '$sandbox/out.log' '$STUB_LOG'"
    expect "the environment file names the key path" grep -q "^TLS_KEY_FILE=/run/calc-tls/server.key$" /etc/calc/calc.env
    if [[ "$case_name" == "prod" ]]; then
      expect "prod enables the SDK" grep -q "^OTEL_SDK_DISABLED=false$" /etc/calc/calc.env
      expect "prod sets the sampling ratio" grep -q "^OTEL_TRACES_SAMPLER_ARG=0.05$" /etc/calc/calc.env
    else
      expect "dev disables the SDK" grep -q "^OTEL_SDK_DISABLED=true$" /etc/calc/calc.env
    fi
    if [[ "$case_name" == "signal-failure-ignored" ]]; then
      expect "the failed signal call is ignored" grep -q "signal call failed; ignored" /var/log/calc/system.log
    fi
    ;;
  unhealthy)
    expect "exits with an error" test "$status" -ne 0
    expect "the failure signal was sent" calls "cfn-signal --success false"
    expect "no success signal" no_calls "cfn-signal --success true"
    ;;
  local-unhealthy)
    expect "exits with an error" test "$status" -ne 0
    expect "the failure signal was sent" calls "cfn-signal --success false"
    expect "the target was never asked for" no_calls "describe-target-health"
    expect "no success signal" no_calls "cfn-signal --success true"
    ;;
  hook-healthy | hook-signal-failure-ignored)
    expect "exits with success" test "$status" -eq 0
    expect "the launch hook is completed with CONTINUE" calls "lifecycle-hook-name launch-hook-example .*result CONTINUE --instance-id i-0stub"
    expect "no ABANDON" no_calls "result ABANDON"
    expect "no CloudFormation signal" no_calls "^cfn-signal "
    expect "the target is never asked for" no_calls "describe-target-health"
    expect "the signal tool is not installed" no_calls "aws-cfn-bootstrap"
    expect "the drain hook is in the environment file" grep -q "^LIFECYCLE_HOOK_NAME=hook-example$" /etc/calc/calc.env
    if [[ "$case_name" == "hook-signal-failure-ignored" ]]; then
      expect "the call is tried three times" test "$(grep -c complete-lifecycle-action "$STUB_LOG")" -eq 3
      expect "the failed call is ignored" grep -q "launch hook was not completed; ignored" /var/log/calc/system.log
    fi
    ;;
  hook-local-unhealthy | hook-mismatch)
    expect "exits with an error" test "$status" -ne 0
    expect "the launch hook is completed with ABANDON" calls "lifecycle-hook-name launch-hook-example .*result ABANDON --instance-id i-0stub"
    expect "no CONTINUE" no_calls "result CONTINUE"
    expect "one hook call" test "$(grep -c complete-lifecycle-action "$STUB_LOG")" -eq 1
    if [[ "$case_name" == "hook-mismatch" ]]; then
      expect "nothing was extracted" test ! -e /opt/calc/instance
    fi
    ;;
esac
if [[ "$problems" -ne 0 ]]; then
  echo "--- output of the run"
  cat "$sandbox/out.log"
  echo "--- system log"
  cat /var/log/calc/system.log 2> /dev/null || true
  echo "--- stub calls"
  cat "$STUB_LOG"
fi
rm -rf "$sandbox"
[[ "$problems" -eq 0 ]]
