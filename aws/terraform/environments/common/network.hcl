# VPC, subnets, route tables, gateway endpoints with their policies, NAT Elastic IP and security groups.
locals {
  env_vars = read_terragrunt_config(find_in_parent_folders("env.hcl"))

  # The S3 endpoint policy names the artifacts bucket of the account add-ons. The caller reads it at run time:
  #   TG_ARTIFACT_BUCKET  name read from SSM /addons/org/sam-artifacts/bucket-name
  bucket = get_env("TG_ARTIFACT_BUCKET", "")

  # Commands that never write the policy accept a placeholder; plan and apply stop without the real value.
  offline = contains(["init", "validate", "output", "show", "render", "destroy", "state"], get_terraform_command())
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/network"
}

inputs = {
  vpc_cidr                            = local.env_vars.locals.vpc_cidr
  amazon_linux_repository_bucket_name = local.env_vars.locals.amazon_linux_repository_bucket_name
  artifacts_bucket_name               = local.bucket != "" ? local.bucket : local.offline ? "placeholder-artifacts" : tonumber("set TG_ARTIFACT_BUCKET before plan or apply")
}
