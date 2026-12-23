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

variable "alerts_topic_arn" {
  type        = string
  description = "Alerts topic (ALARM and OK actions)."
}

variable "load_balancer_arn_suffix" {
  type        = string
  description = "ARN suffix of the load balancer (dimension)."
}

variable "target_group_arn_suffix" {
  type        = string
  description = "ARN suffix of the target group (dimension)."
}

variable "history_table_name" {
  type        = string
  description = "History table (dimension)."
}

variable "history_queue_name" {
  type        = string
  description = "History queue (dimension)."
}

variable "history_dlq_name" {
  type        = string
  description = "History dead-letter queue (dimension)."
}

variable "events_dlq_name" {
  type        = string
  description = "Events dead-letter queue (dimension)."
}

variable "group_name" {
  type        = string
  description = "Auto Scaling group (dimension)."
}

variable "api_log_group_name" {
  type        = string
  description = "API log group (dimension)."
}

variable "switch_function_name" {
  type        = string
  description = "NAT switch function (dimension)."
}

variable "switch_dlq_name" {
  type        = string
  description = "NAT switch dead-letter queue (dimension)."
}

variable "min_size" {
  type        = number
  description = "Minimum servers (healthy-below-min threshold)."
}

variable "max_size" {
  type        = number
  description = "Maximum servers (at-max threshold)."
}
