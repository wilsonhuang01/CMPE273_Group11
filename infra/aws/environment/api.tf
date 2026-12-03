# Client endpoint (action T): an internet-facing Application Load Balancer that accepts
# HTTPS/2 gRPC only from api_allowed_cidrs and forwards it to the coordinator over TLS.
#
# Authentication is the coordinator's bearer-token interceptor (optimizer-api-token):
# every RPC except the standard gRPC health check is refused with UNAUTHENTICATED before
# any task data is read. The load balancer health check calls grpc.health.v1.Health,
# which reports SERVING only while the coordinator's dependencies are ready.
#
# Without api_allowed_cidrs nothing here exists and the coordinator is reachable only
# from inside the VPC (workers and the scheduler).

resource "aws_security_group" "api" {
  count       = local.api_enabled ? 1 : 0
  name        = "${local.name}-api"
  description = "Client API load balancer (${var.environment})"
  vpc_id      = aws_vpc.main.id
  tags        = { Name = "${local.name}-api" }
}

resource "aws_vpc_security_group_ingress_rule" "api_https" {
  for_each          = local.api_enabled ? toset(var.api_allowed_cidrs) : toset([])
  security_group_id = aws_security_group.api[0].id
  cidr_ipv4         = each.value
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  description       = "HTTPS gRPC from an allowed client network"
}

resource "aws_vpc_security_group_egress_rule" "api_to_coordinator" {
  count                        = local.api_enabled ? 1 : 0
  security_group_id            = aws_security_group.api[0].id
  referenced_security_group_id = aws_security_group.workload["coordinator"].id
  ip_protocol                  = "tcp"
  from_port                    = local.ports.grpc
  to_port                      = local.ports.grpc
  description                  = "gRPC to coordinator tasks"
}

resource "aws_vpc_security_group_ingress_rule" "coordinator_from_api" {
  count                        = local.api_enabled ? 1 : 0
  security_group_id            = aws_security_group.workload["coordinator"].id
  referenced_security_group_id = aws_security_group.api[0].id
  ip_protocol                  = "tcp"
  from_port                    = local.ports.grpc
  to_port                      = local.ports.grpc
  description                  = "coordinator-grpc-from-api"
}

# --- Certificate and DNS --------------------------------------------------------------

resource "aws_acm_certificate" "api" {
  count             = local.api_enabled && local.api_zone ? 1 : 0
  domain_name       = var.api_domain_name
  validation_method = "DNS"
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "api_validation" {
  for_each = local.api_enabled && local.api_zone ? {
    for option in aws_acm_certificate.api[0].domain_validation_options : option.domain_name => option
  } : {}
  zone_id         = var.api_hosted_zone_id
  name            = each.value.resource_record_name
  type            = each.value.resource_record_type
  records         = [each.value.resource_record_value]
  ttl             = 300
  allow_overwrite = true
}

resource "aws_acm_certificate_validation" "api" {
  count                   = local.api_enabled && local.api_zone ? 1 : 0
  certificate_arn         = aws_acm_certificate.api[0].arn
  validation_record_fqdns = [for record in aws_route53_record.api_validation : record.fqdn]
}

locals {
  api_certificate = (
    !local.api_enabled ? "" :
    local.api_zone ? aws_acm_certificate_validation.api[0].certificate_arn : var.api_certificate_arn
  )
}

# --- Load balancer -------------------------------------------------------------------------

resource "aws_lb" "api" {
  count                      = local.api_enabled ? 1 : 0
  name                       = substr("${local.name}-api", 0, 32)
  internal                   = false
  load_balancer_type         = "application"
  subnets                    = [for subnet in aws_subnet.ingress : subnet.id]
  security_groups            = [aws_security_group.api[0].id]
  drop_invalid_header_fields = true
  enable_deletion_protection = local.retain
  # Uploads and result downloads stream for up to the transfer limit.
  idle_timeout = 300
  tags         = { Name = "${local.name}-api" }
}

resource "aws_lb_target_group" "api" {
  count                = local.api_enabled ? 1 : 0
  name                 = substr("${local.name}-grpc", 0, 32)
  port                 = local.ports.grpc
  protocol             = "HTTPS"
  protocol_version     = "GRPC"
  target_type          = "ip"
  vpc_id               = aws_vpc.main.id
  deregistration_delay = 30

  health_check {
    enabled             = true
    protocol            = "HTTPS"
    port                = "traffic-port"
    path                = "/grpc.health.v1.Health/Check"
    matcher             = "0"
    interval            = 10
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "api" {
  count             = local.api_enabled ? 1 : 0
  load_balancer_arn = aws_lb.api[0].arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = local.api_certificate

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.api[0].arn
  }
}

resource "aws_route53_record" "api" {
  count   = local.api_enabled && local.api_zone ? 1 : 0
  zone_id = var.api_hosted_zone_id
  name    = var.api_domain_name
  type    = "A"
  alias {
    name                   = aws_lb.api[0].dns_name
    zone_id                = aws_lb.api[0].zone_id
    evaluate_target_health = true
  }
}
