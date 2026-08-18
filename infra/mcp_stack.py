from aws_cdk import (
    CfnOutput,
    Duration,
    Stack,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_ec2 as ec2,
    aws_ecs as ecs,
    aws_ecs_patterns as ecs_patterns,
    aws_iam as iam,
)
from constructs import Construct


class McpS3ServerStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        auth0_domain: str,
        auth0_client_id: str,
        auth0_audience: str,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Single NAT gateway (not one per AZ) — this is a low-traffic read-only
        # API server, doesn't need per-AZ NAT redundancy.
        vpc = ec2.Vpc(self, "Vpc", max_azs=2, nat_gateways=1)

        cluster = ecs.Cluster(self, "Cluster", vpc=vpc)

        service = ecs_patterns.ApplicationLoadBalancedFargateService(
            self,
            "Service",
            cluster=cluster,
            cpu=256,
            memory_limit_mib=512,
            desired_count=1,
            public_load_balancer=True,
            circuit_breaker=ecs.DeploymentCircuitBreaker(rollback=True),
            min_healthy_percent=100,
            task_image_options=ecs_patterns.ApplicationLoadBalancedTaskImageOptions(
                image=ecs.ContainerImage.from_asset(
                    "..",
                    exclude=[".venv", "infra", "__pycache__", "*.pyc", ".git", ".env"],
                ),
                container_port=8080,
                environment={
                    "AUTH0_DOMAIN": auth0_domain,
                    "AUTH0_CLIENT_ID": auth0_client_id,
                    "AUTH0_AUDIENCE": auth0_audience,
                },
            ),
        )

        # SSE connections are long-lived; the ALB's 60s default idle timeout
        # kills them mid-stream.
        service.load_balancer.set_attribute("idle_timeout.timeout_seconds", "300")

        # /sse requires auth and is a streaming response — neither of which
        # the ALB health checker can handle. /health is unauthenticated.
        service.target_group.configure_health_check(
            path="/health",
            healthy_http_codes="200",
        )

        # Minimal read-only S3 policy from the README. Narrow Resource to
        # specific bucket ARNs once you know which buckets this agent should
        # actually see.
        service.task_definition.task_role.add_to_policy(
            iam.PolicyStatement(
                sid="S3ReadOnly",
                effect=iam.Effect.ALLOW,
                actions=[
                    "s3:ListAllMyBuckets",
                    "s3:ListBucket",
                    "s3:GetBucketAcl",
                    "s3:GetBucketPolicyStatus",
                    "s3:GetBucketPolicy",
                ],
                resources=["*"],
            )
        )

        # CloudFront terminates TLS on its own *.cloudfront.net domain, so
        # MCP clients (Claude Desktop) that require an https:// connector URL
        # have one without us owning a domain or provisioning a certificate.
        # The ALB behind it stays plain HTTP.
        distribution = cloudfront.Distribution(
            self,
            "Distribution",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.HttpOrigin(
                    service.load_balancer.load_balancer_dns_name,
                    protocol_policy=cloudfront.OriginProtocolPolicy.HTTP_ONLY,
                ),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
                # This is a dynamic, auth-protected API — nothing here should
                # be cached at the edge.
                cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                # SSE needs the Authorization header forwarded to the origin;
                # CloudFront strips it by default unless a policy says otherwise.
                origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER,
            ),
        )

        CfnOutput(self, "LoadBalancerDNS", value=service.load_balancer.load_balancer_dns_name)
        CfnOutput(self, "DistributionURL", value=f"https://{distribution.distribution_domain_name}")
