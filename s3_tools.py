"""
S3 tool handlers.

These are intentionally thin wrappers around boto3 — no business logic —
so the IAM task role's policy stays easy to reason about: every action
this file can take maps 1:1 to an IAM permission you can grant or deny.

Credentials come from the ECS task role automatically (boto3 picks them
up from the container credentials endpoint) — nothing is hardcoded here.
"""

import logging

import boto3
from botocore.exceptions import ClientError
from mcp.server.fastmcp import FastMCP

logger = logging.getLogger("mcp-s3-server.tools.s3")

s3 = boto3.client("s3")


def register_s3_tools(mcp: FastMCP) -> None:

    @mcp.tool()
    def list_buckets() -> list[dict]:
        """List all S3 buckets in this AWS account, with creation date."""
        try:
            resp = s3.list_buckets()
        except ClientError as e:
            logger.error("list_buckets failed: %s", e)
            raise RuntimeError(f"Could not list buckets: {e.response['Error']['Message']}")

        return [
            {"name": b["Name"], "created": b["CreationDate"].isoformat()}
            for b in resp.get("Buckets", [])
        ]

    @mcp.tool()
    def list_objects(bucket: str, prefix: str = "", max_keys: int = 50) -> list[dict]:
        """List objects in a bucket, optionally filtered by key prefix.

        Args:
            bucket: Name of the S3 bucket.
            prefix: Only return keys starting with this prefix.
            max_keys: Maximum number of objects to return (default 50).
        """
        try:
            resp = s3.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=max_keys)
        except ClientError as e:
            logger.error("list_objects failed for bucket=%s: %s", bucket, e)
            raise RuntimeError(
                f"Could not list objects in '{bucket}': {e.response['Error']['Message']}"
            )

        return [
            {"key": o["Key"], "size": o["Size"], "last_modified": o["LastModified"].isoformat()}
            for o in resp.get("Contents", [])
        ]

    @mcp.tool()
    def get_bucket_public_access(bucket: str) -> dict:
        """Check whether a bucket is publicly accessible via its ACL or bucket policy.

        Args:
            bucket: Name of the S3 bucket.
        """
        result = {"bucket": bucket, "public_acl": False, "has_public_policy": False, "details": []}

        try:
            acl = s3.get_bucket_acl(Bucket=bucket)
            for grant in acl.get("Grants", []):
                uri = grant.get("Grantee", {}).get("URI", "")
                if "AllUsers" in uri or "AuthenticatedUsers" in uri:
                    result["public_acl"] = True
                    result["details"].append(f"ACL grants {grant.get('Permission')} to {uri}")
        except ClientError as e:
            result["details"].append(f"Could not read ACL: {e.response['Error']['Message']}")

        try:
            status = s3.get_bucket_policy_status(Bucket=bucket)
            result["has_public_policy"] = status["PolicyStatus"]["IsPublic"]
        except ClientError as e:
            if e.response["Error"]["Code"] != "NoSuchBucketPolicy":
                result["details"].append(
                    f"Could not read policy status: {e.response['Error']['Message']}"
                )

        return result

    @mcp.tool()
    def get_bucket_size(bucket: str) -> dict:
        """Estimate a bucket's object count and total size by paginating its contents.

        Note: for very large buckets, S3 Storage Lens or CloudWatch storage
        metrics are cheaper/faster than a full listing — this is fine for
        buckets up to a few hundred thousand objects.

        Args:
            bucket: Name of the S3 bucket.
        """
        paginator = s3.get_paginator("list_objects_v2")
        total_size = 0
        total_count = 0
        try:
            for page in paginator.paginate(Bucket=bucket):
                for obj in page.get("Contents", []):
                    total_size += obj["Size"]
                    total_count += 1
        except ClientError as e:
            raise RuntimeError(f"Could not size bucket '{bucket}': {e.response['Error']['Message']}")

        return {
            "bucket": bucket,
            "object_count": total_count,
            "total_size_bytes": total_size,
            "total_size_mb": round(total_size / (1024 * 1024), 2),
        }
