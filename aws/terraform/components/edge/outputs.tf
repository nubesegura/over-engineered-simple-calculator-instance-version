output "target_group_arn" {
  description = "ARN of the instance target group."
  value       = module.alb.target_group_arns["instance"]
}

output "target_group_arn_suffix" {
  description = "ARN suffix of the instance target group (alarm dimension)."
  value       = module.alb.target_group_arn_suffixes["instance"]
}

output "load_balancer_arn_suffix" {
  description = "ARN suffix of the load balancer (alarm dimension)."
  value       = module.alb.arn_suffix
}

output "listener_arn" {
  description = "ARN of the HTTPS listener."
  value       = module.alb.https_listener_arn
}

output "dns_name" {
  description = "DNS name of the load balancer."
  value       = module.alb.dns_name
}
