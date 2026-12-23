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

variable "vpc_id" {
  type        = string
  description = "VPC of the target group."
}

variable "public_subnet_ids" {
  type        = list(string)
  description = "Public subnets of both zones."
}

variable "alb_security_group_id" {
  type        = string
  description = "Security group of the load balancer."
}

variable "access_logs_prefix" {
  type        = string
  description = "Prefix of the access logs: <repository>/<environment>."
}

variable "web_acl_arn" {
  type        = string
  description = "Regional web ACL of the account add-ons; null associates none."
  default     = null
}

variable "allow_internet_without_web_acl" {
  type        = bool
  description = "Accept the public load balancer without a web ACL."
  default     = false
}

variable "deletion_protection" {
  type        = bool
  description = "Deletion protection of the load balancer."
  default     = true
}
