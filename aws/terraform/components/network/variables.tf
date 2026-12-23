variable "context" {
  type        = string
  description = "Functional context shared by every resource of the workload (naming segment)."
}

variable "region_code" {
  type        = string
  description = "Region code without dashes (naming segment)."
}

variable "env_type" {
  type        = string
  description = "Environment type, always the last segment of every name."
}

variable "vpc_cidr" {
  type        = string
  description = "IPv4 CIDR block of the VPC, a /24 registered in the IP plan (split in four /26 subnets)."

  validation {
    condition     = can(cidrnetmask(var.vpc_cidr)) && endswith(var.vpc_cidr, ".0/24")
    error_message = "vpc_cidr must be an IPv4 /24 block that ends in .0/24."
  }
}

variable "amazon_linux_repository_bucket_name" {
  type        = string
  description = "Regional bucket of the Amazon Linux 2023 package repositories, readable through the S3 endpoint."

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", var.amazon_linux_repository_bucket_name))
    error_message = "amazon_linux_repository_bucket_name must be an S3 bucket name."
  }
}

variable "artifacts_bucket_name" {
  type        = string
  description = "Artifacts bucket of the account add-ons; only the prefix of this repository and environment is readable through the S3 endpoint."

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", var.artifacts_bucket_name))
    error_message = "artifacts_bucket_name must be an S3 bucket name."
  }
}
