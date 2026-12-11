"""Small S3 adapter for temporary worker result markers."""

from __future__ import annotations

import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


class MarkerStore:
    """Read and write markers inside one configured staging prefix."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        bucket: str,
        prefix: str,
        region: str,
        addressing_style: str,
        access_key_id: str,
        secret_access_key: str,
    ) -> None:
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            region_name=region,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            config=Config(
                s3={"addressing_style": addressing_style},
                response_checksum_validation="when_required",
                request_checksum_calculation="when_required",
            ),
        )

    def key_for(self, request_id: str) -> str:
        """Return the only marker key one request may write."""

        return f"{self.prefix}/results/{request_id}.json"

    def read_text(self, key: str) -> str | None:
        """Return a marker body, or None when it does not exist."""

        self._validate_key(key)
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {
                "NoSuchKey",
                "404",
            }:
                return None
            raise
        return response["Body"].read().decode()

    def write_text(
        self,
        key: str,
        body: str,
        *,
        content_type: str = "application/json",
    ) -> None:
        """Write one deterministic UTF-8 text object under this store's prefix."""

        self._validate_key(key)
        self._client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=body.encode("utf-8"),
            ContentType=content_type,
        )

    def list_keys(self, subprefix: str = "") -> set[str]:
        """List all existing marker keys under this store's staging prefix."""

        clean = subprefix.strip("/")
        full_prefix = f"{self.prefix}/{clean}/" if clean else f"{self.prefix}/"
        paginator = self._client.get_paginator("list_objects_v2")
        keys: set[str] = set()
        for page in paginator.paginate(Bucket=self.bucket, Prefix=full_prefix):
            for item in page.get("Contents", ()):
                keys.add(str(item["Key"]))
        return keys

    def probe(self) -> None:
        """Prove bounded write/read/delete access under the doctor prefix."""

        self.probe_bucket()
        key = f"{self.prefix}/doctor/{uuid.uuid4().hex}.json"
        body = '{"doctor":"ok"}'
        self.write_text(key, body)
        try:
            if self.read_text(key) != body:
                raise RuntimeError("staging probe returned unexpected content")
        finally:
            self._client.delete_object(Bucket=self.bucket, Key=key)

    def probe_bucket(self) -> None:
        """Confirm the configured staging bucket is reachable."""

        self._client.head_bucket(Bucket=self.bucket)

    def _validate_key(self, key: str) -> None:
        if not key.startswith(self.prefix + "/"):
            raise ValueError(f"marker key is outside staging prefix: {key}")
