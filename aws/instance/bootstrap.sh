#!/bin/bash
# Instance bootstrap (task 12.2), run by user-data.sh after the verified bundle is extracted to /opt/calc.
# Configuration arrives in exported variables (see REQUIRED below); there is no secret in any of them.
# The only secret is the per-instance TLS key: generated here on a tmpfs without swap, mode 0600, owned by
# the service user, never printed (S-03). Do not add tracing, key echo or openssl output to this script.
set -eu -o pipefail
umask 022

readonly APP_USER="calc"
readonly INSTALL_DIR="/opt/calc"
readonly LOG_DIR="/var/log/calc"
readonly STATE_DIR="/run/calc"
readonly TLS_DIR="/run/calc-tls"
readonly ENV_DIR="/etc/calc"
readonly ENV_FILE="$ENV_DIR/calc.env"
readonly AGENT_CONFIG="/opt/aws/amazon-cloudwatch-agent/etc/calc-agent.json"
readonly HEALTH_URL="https://127.0.0.1:8443/api/instance/v1/health"
readonly LOCAL_HEALTH_TIMEOUT="${LOCAL_HEALTH_TIMEOUT:-120}"
readonly LOCAL_POLL_INTERVAL="${LOCAL_POLL_INTERVAL:-5}"
readonly TARGET_POLL_INTERVAL="${TARGET_POLL_INTERVAL:-10}"
readonly TARGET_POLL_TIMEOUT="${TARGET_POLL_TIMEOUT:-240}"

REQUIRED="ENVIRONMENT ALLOWED_ORIGIN COGNITO_USER_POOL_ID COGNITO_APP_CLIENT_ID AWS_REGION HISTORY_TABLE_NAME
HISTORY_INDEX_NAME EVENT_BUS_NAME HISTORY_QUEUE_URL AUTOSCALING_GROUP_NAME LIFECYCLE_HOOK_NAME TARGET_GROUP_ARN
STACK_NAME SIGNAL_RESOURCE_ID INSTANCE_ID"

SIGNALLED=0

log() { printf '%s bootstrap: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

send_signal() {
  SIGNALLED=1
  cfn-signal --success "$1" --stack "$STACK_NAME" --resource "$SIGNAL_RESOURCE_ID" \
    --region "$AWS_REGION" --id "$INSTANCE_ID" || log "signal call failed; ignored"
}

# shellcheck disable=SC2329  # invoked through the EXIT trap below
on_exit() {
  local code=$?
  if [[ "$SIGNALLED" -eq 0 ]]; then
    [[ "$code" -ne 0 ]] && log "failed with status $code"
    send_signal false
  fi
  exit "$code"
}

die() {
  log "error: $*"
  exit 1
}

# 0. Configuration check, failure signal on any later error, service user and directories;
# from the redirection below everything is appended to the system log (shipped by the agent).
for name in $REQUIRED; do
  [[ -n "${!name:-}" ]] || { echo "bootstrap: the variable $name is required"; exit 1; }
done
trap on_exit EXIT
case "$ENVIRONMENT" in dev | prod) ;; *) die "ENVIRONMENT must be dev or prod" ;; esac
if ! id "$APP_USER" > /dev/null 2>&1; then
  useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /sbin/nologin "$APP_USER"
fi
install -d -m 0755 "$LOG_DIR"
install -m 0644 /dev/null "$LOG_DIR/system.log"
install -m 0640 -o "$APP_USER" -g "$APP_USER" /dev/null "$LOG_DIR/api.log"
install -m 0640 -o "$APP_USER" -g "$APP_USER" /dev/null "$LOG_DIR/worker.log"
exec >> "$LOG_DIR/system.log" 2>&1

log "starting for environment $ENVIRONMENT, bundle commit $(cat "$INSTALL_DIR/COMMIT" 2> /dev/null || echo unknown)"

# 1. Packages from the Amazon Linux repositories (through the S3 gateway endpoint): agent and signal tool.
dnf install -y -q --setopt=install_weak_deps=False amazon-cloudwatch-agent aws-cfn-bootstrap

# 2. CloudWatch agent: ships only the three log files (and, in prod, receives traces on 127.0.0.1).
install -m 0644 "$INSTALL_DIR/instance/cloudwatch-agent/agent-$ENVIRONMENT.json" "$AGENT_CONFIG"
/opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -s -c "file:$AGENT_CONFIG" > /dev/null 2>&1 \
  || die "the CloudWatch agent did not start"
install -m 0644 "$INSTALL_DIR/instance/logrotate/calc" /etc/logrotate.d/calc

# 3. Per-instance self-signed certificate (RSA 2048, valid one day) on a tmpfs without swap.
if [[ -n "$(swapon --noheadings --show=NAME 2> /dev/null)" ]]; then
  swapoff -a || die "swap could not be turned off"
fi
install -d -m 0755 -o "$APP_USER" -g "$APP_USER" "$STATE_DIR"
install -d -m 0700 "$TLS_DIR"
mountpoint -q "$TLS_DIR" || mount -t tmpfs -o size=1m,mode=0700,nosuid,nodev,noexec tmpfs "$TLS_DIR"
[[ "$(stat -f -c %T "$TLS_DIR")" == "tmpfs" ]] || die "the key directory is not a tmpfs"
chown "$APP_USER:$APP_USER" "$TLS_DIR"
(umask 077 && openssl req -x509 -newkey rsa:2048 -noenc -days 1 -subj "/CN=calculator-instance" \
  -keyout "$TLS_DIR/server.key" -out "$TLS_DIR/server.crt" > /dev/null 2>&1) || die "certificate generation failed"
chown "$APP_USER:$APP_USER" "$TLS_DIR/server.key" "$TLS_DIR/server.crt"
chmod 0600 "$TLS_DIR/server.key" "$TLS_DIR/server.crt"

# 4. Environment file for both units (names of aws_root.py); values are checked before they are written.
install -d -m 0755 "$ENV_DIR"
env_tmp="$(mktemp "$ENV_DIR/.calc.env.XXXXXX")"
put() {
  [[ "$2" =~ ^[A-Za-z0-9_.:/@*+-]+$ ]] || die "the value of $1 has characters that are not allowed"
  printf '%s=%s\n' "$1" "$2" >> "$env_tmp"
}
put ENVIRONMENT "$ENVIRONMENT"
put ALLOWED_ORIGIN "$ALLOWED_ORIGIN"
put COGNITO_USER_POOL_ID "$COGNITO_USER_POOL_ID"
put COGNITO_APP_CLIENT_ID "$COGNITO_APP_CLIENT_ID"
put LOG_LEVEL INFO
put AWS_REGION "$AWS_REGION"
put HISTORY_TABLE_NAME "$HISTORY_TABLE_NAME"
put HISTORY_INDEX_NAME "$HISTORY_INDEX_NAME"
put EVENT_BUS_NAME "$EVENT_BUS_NAME"
put HISTORY_QUEUE_URL "$HISTORY_QUEUE_URL"
put AUTOSCALING_GROUP_NAME "$AUTOSCALING_GROUP_NAME"
put LIFECYCLE_HOOK_NAME "$LIFECYCLE_HOOK_NAME"
put HEARTBEAT_FILE "$STATE_DIR/heartbeat"
put TLS_CERTIFICATE_FILE "$TLS_DIR/server.crt"
put TLS_KEY_FILE "$TLS_DIR/server.key"
put PYTHONPATH "$INSTALL_DIR/site-packages:$INSTALL_DIR/app"
put PYTHONDONTWRITEBYTECODE 1
if [[ "$ENVIRONMENT" == "prod" ]]; then
  put OTEL_SDK_DISABLED false
  put OTEL_TRACES_SAMPLER_ARG 0.05
else
  put OTEL_SDK_DISABLED true
fi
chmod 0600 "$env_tmp"
mv "$env_tmp" "$ENV_FILE"

# 5. Units: install and start (worker first, so the heartbeat exists when the API health check looks for it).
install -m 0644 "$INSTALL_DIR/instance/systemd/calc-api.service" /etc/systemd/system/calc-api.service
install -m 0644 "$INSTALL_DIR/instance/systemd/calc-worker.service" /etc/systemd/system/calc-worker.service
systemctl daemon-reload
systemctl enable --now calc-worker.service calc-api.service

# 6. Local health check, then the load balancer's view of this instance.
local_health_ok() {
  local deadline=$((SECONDS + LOCAL_HEALTH_TIMEOUT)) code
  while ((SECONDS < deadline)); do
    code="$(curl --silent --insecure --output /dev/null --write-out '%{http_code}' --max-time 5 "$HEALTH_URL" || true)"
    [[ "$code" == "200" ]] && return 0
    sleep "$LOCAL_POLL_INTERVAL"
  done
  return 1
}

target_healthy() {
  local deadline=$((SECONDS + TARGET_POLL_TIMEOUT)) state
  while ((SECONDS < deadline)); do
    state="$(aws elbv2 describe-target-health --target-group-arn "$TARGET_GROUP_ARN" --targets "Id=$INSTANCE_ID" \
      --query 'TargetHealthDescriptions[0].TargetHealth.State' --output text 2> /dev/null || true)"
    [[ "$state" == "healthy" ]] && return 0
    sleep "$TARGET_POLL_INTERVAL"
  done
  return 1
}

local_health_ok || die "the local health check did not answer 200"
log "local health check answered 200; waiting for the target to be healthy"
if target_healthy; then
  log "target is healthy; sending the success signal"
  send_signal true
  exit 0
fi
die "the target did not become healthy in ${TARGET_POLL_TIMEOUT}s"
