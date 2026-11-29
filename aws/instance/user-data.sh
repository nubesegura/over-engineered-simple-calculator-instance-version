#!/bin/bash
# Launch template user data (task 12.2). The app template fills the dollar-brace placeholders below with Fn::Sub
# (the file has no other brace expansion on purpose; the comments must not contain any either). Only plain configuration and resource names: no secret.
# It downloads the bundle, refuses a SHA-256 mismatch before extracting, then runs the bootstrap from the bundle.
# shellcheck disable=SC2016
set -eu -o pipefail

BUNDLE_BUCKET='${ArtifactsBucketName}'
BUNDLE_KEY='${BundleKey}'
BUNDLE_SHA256='${BundleSha256}'
export ENVIRONMENT='${EnvType}'
export ALLOWED_ORIGIN='${AllowedOrigin}'
export COGNITO_USER_POOL_ID='${CognitoUserPoolId}'
export COGNITO_APP_CLIENT_ID='${CognitoAppClientId}'
export AWS_REGION='${AWS::Region}'
export HISTORY_TABLE_NAME='${HistoryTableName}'
export HISTORY_INDEX_NAME='${HistoryIndexName}'
export EVENT_BUS_NAME='${EventBusName}'
export HISTORY_QUEUE_URL='${HistoryQueueUrl}'
export AUTOSCALING_GROUP_NAME='${AutoScalingGroupName}'
export LIFECYCLE_HOOK_NAME='${LifecycleHookName}'
export TARGET_GROUP_ARN='${TargetGroupArn}'
export STACK_NAME='${AWS::StackName}'
export SIGNAL_RESOURCE_ID='AutoScalingGroup'
export AWS_DEFAULT_REGION="$AWS_REGION"

TOKEN="$(curl -sf -m 5 -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' http://169.254.169.254/latest/api/token)"
INSTANCE_ID="$(curl -sf -m 5 -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/instance-id)"
export INSTANCE_ID

fail() {
  echo "user-data: $1" >&2
  aws cloudformation signal-resource --stack-name "$STACK_NAME" --logical-resource-id "$SIGNAL_RESOURCE_ID" \
    --unique-id "$INSTANCE_ID" --status FAILURE --region "$AWS_REGION" > /dev/null 2>&1 || true
  exit 1
}

[[ "$BUNDLE_SHA256" =~ ^[0-9a-f]{64}$ ]] || fail "the bundle SHA-256 is not a lowercase hexadecimal digest"
work="$(mktemp -d /var/tmp/bundle.XXXXXX)"
aws s3 cp "s3://$BUNDLE_BUCKET/$BUNDLE_KEY" "$work/bundle.tar.gz" --only-show-errors || fail "bundle download failed"
echo "$BUNDLE_SHA256  $work/bundle.tar.gz" | sha256sum --check --status || fail "bundle SHA-256 mismatch"
mkdir -p /opt/calc
tar -xzf "$work/bundle.tar.gz" -C /opt/calc --no-same-owner || fail "bundle extraction failed"
rm -rf "$work"
exec /opt/calc/instance/bootstrap.sh
