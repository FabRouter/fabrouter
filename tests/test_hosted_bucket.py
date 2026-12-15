"""Hosted files mirrored to a bucket, for servers with several instances (e.g. AWS Lambda)."""
import asyncio
import pathlib
import shutil
from types import SimpleNamespace

import pytest

from fabrouter import server


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def upload_file(self, path: str, bucket: str, key: str) -> None:
        self.objects[(bucket, key)] = pathlib.Path(path).read_bytes()

    def download_file(self, bucket: str, key: str, path: str) -> None:
        pathlib.Path(path).write_bytes(self.objects[(bucket, key)])

    def head_object(self, Bucket: str, Key: str) -> dict:
        if (Bucket, Key) not in self.objects:
            raise KeyError(Key)
        return {}

    def generate_presigned_url(self, op: str, ExpiresIn: int, Params: dict) -> str:
        return f"https://s3.example/{Params['Bucket']}/{Params['Key']}?sig=x"


@pytest.fixture
def bucket(tmp_path, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(server, "_s3", lambda: s3)
    monkeypatch.setitem(server.HOSTED, "on", True)
    monkeypatch.setitem(server.HOSTED, "files_dir", tmp_path)
    monkeypatch.setitem(server.HOSTED, "public_url", "https://mcp.example")
    monkeypatch.setitem(server.HOSTED, "bucket", "files-bucket")
    monkeypatch.setenv("FABROUTER_DEMAND_LOG", "off")
    return s3, tmp_path


def _get(file_id: str, name: str):
    return asyncio.run(server.get_file(SimpleNamespace(path_params={"file_id": file_id, "name": name})))


def test_files_are_mirrored_and_served_from_another_instance(bucket):
    s3, files_dir = bucket
    out = server.design_part("standoff", {"length": 20}, None)
    url = out["files"]["step"]
    assert url.startswith("https://mcp.example/files/")
    file_id, name = url.rsplit("/", 2)[-2:]
    assert ("files-bucket", f"{file_id}/{name}") in s3.objects
    assert _get(file_id, name).status_code == 200  # same instance: served from disk

    shutil.rmtree(files_dir / file_id)  # another instance has none of it on disk
    r = _get(file_id, name)
    assert r.status_code == 302 and r.headers["location"].startswith("https://s3.example/files-bucket/")
    assert _get(file_id, "nothing.step").status_code == 404
    assert _get("../../etc", "passwd").status_code == 404

    local = server._local_file(url)  # a later tool call reading a file another instance made
    assert local.read_bytes() == s3.objects[("files-bucket", f"{file_id}/{name}")]
