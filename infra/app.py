#!/usr/bin/env python3
import aws_cdk as cdk

from mcp_stack import McpS3ServerStack

app = cdk.App()

REQUIRED_CONTEXT = ["auth0_domain", "auth0_client_id", "auth0_audience"]
context = {key: app.node.try_get_context(key) for key in REQUIRED_CONTEXT}
missing = [key for key, value in context.items() if not value]
if missing:
    raise SystemExit(
        f"Missing required CDK context: {', '.join(missing)}. "
        "Pass each as -c key=value (e.g. `cdk deploy -c auth0_domain=your-tenant.us.auth0.com "
        "-c auth0_client_id=... -c auth0_audience=...`), or add them to infra/cdk.context.json "
        "(gitignored) — see README.md for the full Auth0 setup."
    )

McpS3ServerStack(app, "McpS3ServerStack", **context)

app.synth()
