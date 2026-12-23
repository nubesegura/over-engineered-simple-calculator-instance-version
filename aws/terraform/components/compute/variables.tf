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

variable "permissions_boundary_name" {
  type        = string
  description = "Name of the baseline permissions boundary that every role carries."
}

variable "log_retention_days" {
  type        = number
  description = "Retention of the four log groups in days."
}

variable "instance_type" {
  type        = string
  description = "Burstable Graviton instance type (standard credit mode)."
}

variable "min_size" {
  type        = number
  description = "Minimum servers."
}

variable "max_size" {
  type        = number
  description = "Maximum servers; more than the minimum."
}

variable "cpu_target_percent" {
  type        = number
  description = "Average CPU target of the target tracking policy."
}

variable "app_security_group_id" {
  type        = string
  description = "Security group of the servers."
}

variable "private_subnet_ids" {
  type        = list(string)
  description = "Private subnets of both zones."
}

variable "s3_endpoint_id" {
  type        = string
  description = "S3 gateway endpoint (aws:SourceVpce of the bundle read)."
}

variable "dynamodb_endpoint_id" {
  type        = string
  description = "DynamoDB gateway endpoint (aws:SourceVpce of the table access)."
}

variable "kms_key_arn" {
  type        = string
  description = "Data key."
}

variable "history_table_name" {
  type        = string
  description = "History table."
}

variable "history_table_arn" {
  type        = string
  description = "ARN of the history table."
}

variable "event_bus_name" {
  type        = string
  description = "Event bus."
}

variable "event_bus_arn" {
  type        = string
  description = "ARN of the event bus."
}

variable "history_queue_url" {
  type        = string
  description = "URL of the history queue."
}

variable "history_queue_arn" {
  type        = string
  description = "ARN of the history queue."
}

variable "events_dlq_arn" {
  type        = string
  description = "Dead-letter queue of the event rules."
}

variable "alerts_topic_arn" {
  type        = string
  description = "Alerts topic (target of the two rules)."
}

variable "target_group_arn" {
  type        = string
  description = "Target group the servers register in."
}

variable "target_group_arn_suffix" {
  type        = string
  description = "ARN suffix of the target group (request count label)."
}

variable "load_balancer_arn_suffix" {
  type        = string
  description = "ARN suffix of the load balancer (request count label)."
}

variable "artifacts_bucket_name" {
  type        = string
  description = "Artifacts bucket of the account add-ons; holds the application bundle."
}

variable "bundle_key" {
  type        = string
  description = "Object key of the bundle, <repository>/<environment>/<commit>.tar.gz."

  validation {
    condition     = can(regex("^over-engineered-simple-calculator-instance-version/[a-z]+/[A-Za-z0-9._-]+$", var.bundle_key))
    error_message = "bundle_key must be <repository>/<environment>/<file>."
  }
}

variable "bundle_sha256" {
  type        = string
  description = "SHA-256 of the bundle, lowercase hexadecimal."

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.bundle_sha256))
    error_message = "bundle_sha256 must be 64 lowercase hexadecimal characters."
  }
}

variable "allowed_origin" {
  type        = string
  description = "CORS origin of the API."

  validation {
    condition     = can(regex("^([*]|https://[A-Za-z0-9.-]+(:[0-9]+)?)$", var.allowed_origin))
    error_message = "allowed_origin must be an https origin or *."
  }
}

variable "cognito_user_pool_id" {
  type        = string
  description = "Cognito user pool id (an identifier, not a secret)."

  validation {
    condition     = can(regex("^[a-z]{2}-[a-z]+-[0-9]_[A-Za-z0-9]+$", var.cognito_user_pool_id))
    error_message = "cognito_user_pool_id is not a user pool id."
  }
}

variable "cognito_app_client_id" {
  type        = string
  description = "Cognito app client id (an identifier, not a secret)."

  validation {
    condition     = can(regex("^[a-z0-9]{20,}$", var.cognito_app_client_id))
    error_message = "cognito_app_client_id is not an app client id."
  }
}
