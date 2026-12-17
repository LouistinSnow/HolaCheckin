"""发布工作流和桌面客户端共用的更新清单格式。这里只保存验签公钥。"""

from base64 import b64decode
import json
import re
import time
from urllib.parse import quote

from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

from core.settings import GITHUB_REPO, GITHUB_URL


MANIFEST_URL = "https://louistinsnow.github.io/HolaCheckin/latest.json"
RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
VERIFY_KEY = VerifyKey(bytes.fromhex("44f1ba7a2a55165170776cd2562a29d83d7f09837aebb3cbd137e9f24089f589"))
ZIP_NAME = "HolaCheckin-Windows.zip"
MAX_ZIP = 150 * 1024**2
MAX_MANIFEST = 64 * 1024
MAX_AGE = 7 * 86400
MAX_NOTES = 5000


def download_url(tag):
    return f"{GITHUB_URL}/releases/download/{quote(tag, safe='')}/{ZIP_NAME}"


def valid_asset(asset, tag):
    """大小、摘要和地址均绑定到正式仓库的固定附件。"""
    return (
        isinstance(asset, dict) and asset.get("name") == ZIP_NAME
        and asset.get("state") == "uploaded"
        and type(asset.get("size")) is int and 0 < asset["size"] <= MAX_ZIP
        and isinstance(asset.get("digest"), str)
        and re.fullmatch(r"sha256:[0-9a-f]{64}", asset["digest"]) is not None
        and asset.get("browser_download_url") == download_url(tag)
    )


def canonical(data):
    """签名覆盖除 signature 自身外的全部字段。"""
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("清单存在重复字段")
    return obj


def verify_manifest(raw):
    """拒绝签名无效、过期、跨仓库或不符合已知协议的清单。"""
    if len(raw) > MAX_MANIFEST:
        raise ValueError("清单过大")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(data, dict):
            raise ValueError
        signature = b64decode(data.pop("signature"), validate=True)
        VERIFY_KEY.verify(canonical(data), signature)
    except (BadSignatureError, ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("更新清单签名或格式无效") from None
    tag, notes, issued = data.get("tag"), data.get("notes"), data.get("issued_at")
    if not (
        set(data) == {"schema", "repo", "tag", "notes", "issued_at", "asset"}
        and data["schema"] == "hola-update-v1" and data["repo"] == GITHUB_REPO
        and isinstance(tag, str) and re.fullmatch(r"v[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}", tag)
        and isinstance(notes, str) and len(notes) <= MAX_NOTES
        and type(issued) is int and valid_asset(data["asset"], tag)
    ):
        raise ValueError("更新清单的版本或附件无效")
    if not -300 <= time.time() - issued <= MAX_AGE:
        raise ValueError("更新清单已过期或系统时钟有误")
    return data
