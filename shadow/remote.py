"""Season files and the daily log in R2, under shadow/. Never touches hr_bets.db."""
from __future__ import annotations

from infra import r2_sync

PREFIX = "shadow/"


class R2:
    def __init__(self):
        r2_sync._load_dotenv()
        self.bucket, self.client = r2_sync._require_env("R2_BUCKET"), r2_sync._r2_client()

    def pull(self, name, path) -> bool:
        """Download; False only if the object does not exist. Any other error is raised."""
        from botocore.exceptions import ClientError
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".dl")
        try:
            self.client.download_file(self.bucket, f"{PREFIX}{name}.parquet", str(tmp))
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey"):
                return False
            raise
        tmp.replace(path)
        return True

    def push(self, name, path) -> None:
        self.client.upload_file(str(path), self.bucket, f"{PREFIX}{name}.parquet")

    def names(self, folder) -> list[str]:
        pages = self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=f"{PREFIX}{folder}/")
        return [o["Key"][len(PREFIX):-len(".parquet")] for page in pages for o in page.get("Contents", []) if o["Key"].endswith(".parquet")]
