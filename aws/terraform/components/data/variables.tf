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

variable "kms_deletion_window_days" {
  type        = number
  description = "Pending deletion window of the data key in days."
}

variable "event_archive_retention_days" {
  type        = number
  description = "Retention of the event archive in days."
}

variable "table_point_in_time_recovery" {
  type        = bool
  description = "Point-in-time recovery of the history table (prod control)."
}

variable "table_deletion_protection" {
  type        = bool
  description = "Deletion protection of the history table (prod control)."
}

variable "table_contributor_insights" {
  type        = bool
  description = "Contributor Insights of the history table (prod control)."
}

variable "alert_email" {
  type        = string
  description = "Address that receives the alerts. From the environment, never stored in a file."
  sensitive   = true

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alert_email))
    error_message = "alert_email must be an e-mail address."
  }
}
