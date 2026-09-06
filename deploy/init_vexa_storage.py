"""Create the local MinIO bucket using Vexa's own boto3 environment."""

import os

import boto3
from botocore.exceptions import ClientError


def main():
    client = boto3.client(
        "s3",
        endpoint_url="http://" + os.environ["MINIO_ENDPOINT"],
        aws_access_key_id=os.environ["MINIO_ACCESS_KEY"],
        aws_secret_access_key=os.environ["MINIO_SECRET_KEY"],
        region_name="us-east-1",
    )
    bucket = os.environ.get("MINIO_BUCKET", "vexa")
    try:
        client.head_bucket(Bucket=bucket)
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
        client.create_bucket(Bucket=bucket)


if __name__ == "__main__":
    main()
