output "vpc_id" {
  description = "VPC id."
  value       = module.vpc.vpc_id
}

output "public_subnet_ids" {
  description = "Public subnet ids, zone a first."
  value       = module.vpc.public_subnet_ids
}

output "private_subnet_ids" {
  description = "Private subnet ids, zone a first."
  value       = module.vpc.private_subnet_ids
}

output "nat_public_subnet_id" {
  description = "Public subnet where the switch function creates the NAT gateway (zone a)."
  value       = module.vpc.public_subnet_ids[0]
}

output "private_route_table_id" {
  description = "Private route table (the switch function owns its default route)."
  value       = module.vpc.private_route_table_id
}

output "nat_eip_allocation_id" {
  description = "Allocation id of the NAT Elastic IP."
  value       = module.vpc.nat_eip_allocation_id
}

output "s3_endpoint_id" {
  description = "S3 gateway endpoint (aws:SourceVpce of the instance role)."
  value       = module.vpc.s3_endpoint_id
}

output "dynamodb_endpoint_id" {
  description = "DynamoDB gateway endpoint (aws:SourceVpce of the instance role)."
  value       = aws_vpc_endpoint.dynamodb.id
}

output "alb_security_group_id" {
  description = "Load balancer security group."
  value       = module.sg_alb.security_group_id
}

output "app_security_group_id" {
  description = "Instance security group."
  value       = module.sg_app.security_group_id
}
