"""在受保护的 Pages 工作流中，将 GitHub 最新正式发布转换为签名清单。"""

from base64 import b64decode, b64encode
import json
import os
from pathlib import Path
import sys
import time

from nacl.signing import SigningKey

from core.settings import GITHUB_REPO
from core import update_manifest as manifest


def signed_manifest(release, key):
    """只允许 GitHub 已上传且有摘要的唯一正式附件。用应用内公钥回读成品。"""
    if release.get("draft") is not False or release.get("prerelease") is not False or not release.get("published_at"):
        raise ValueError("仅签署已公开的正式版")
    tag = release["tag_name"]
    assets = [a for a in release["assets"] if a.get("name") == manifest.ZIP_NAME]
    if len(assets) != 1 or not manifest.valid_asset(assets[0], tag):
        raise ValueError("正式发布缺少唯一且可校验的 Windows 压缩包")
    data = {
        "schema": "hola-update-v1",
        "repo": GITHUB_REPO,
        "tag": tag,
        "notes": (release.get("body") or "")[:manifest.MAX_NOTES],
        "issued_at": int(time.time()),
        "asset": {k: assets[0][k] for k in ("name", "state", "size", "digest", "browser_download_url")},
    }
    signature = key.sign(manifest.canonical(data)).signature
    raw = manifest.canonical(dict(data, signature=b64encode(signature).decode("ascii"))) + b"\n"
    manifest.verify_manifest(raw)
    return raw


def main():
    release = json.loads(Path(sys.argv[1]).read_bytes())
    key = SigningKey(b64decode(os.environ.pop("HOLA_UPDATE_SIGNING_KEY"), validate=True))
    raw = signed_manifest(release, key)
    output = Path("public")
    output.mkdir(exist_ok=False)
    (output / "latest.json").write_bytes(raw)
    print(f"Verified {release['tag_name']} manifest ({len(raw)} bytes)")


if __name__ == "__main__":
    main()
