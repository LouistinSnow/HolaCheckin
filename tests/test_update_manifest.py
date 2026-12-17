"""用临时密钥模拟发布、静态站点、接口回退及下载校验。"""

from base64 import b64encode
from hashlib import sha256
import io
import json
from pathlib import Path
import tempfile
import time
from unittest import TestCase
from unittest.mock import patch
import zipfile

from nacl.signing import SigningKey

from core import releases, update_manifest as m
from core.settings import CheckinError, GITHUB_REPO
from tools.publish_update import signed_manifest


class Response(io.BytesIO):
    def __init__(self, data, url=m.MANIFEST_URL):
        super().__init__(data)
        self.url = url

    def geturl(self):
        return self.url


class ManifestTests(TestCase):
    def setUp(self):
        self.key = SigningKey.generate()
        self.enterContext(patch.object(m, "VERIFY_KEY", self.key.verify_key))
        self.enterContext(patch.object(releases, "APP_VERSION", "1.5.1"))
        self.network = self.enterContext(patch.object(releases, "_open_github"))
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr(releases.EXE_NAME, b"example")
        self.package = package.getvalue()
        self.asset = dict(name=m.ZIP_NAME, state="uploaded", size=len(self.package),
                          browser_download_url=m.download_url("v1.5.2"),
                          digest="sha256:" + sha256(self.package).hexdigest())
        self.release = dict(tag_name="v1.5.2", assets=[self.asset], body="测试新版 🌱\n升级说明",
                            draft=False, prerelease=False, published_at="2026-12-17T12:00:00Z")
        self.raw = signed_manifest(self.release, self.key)

    def sign(self, data):
        signature = self.key.sign(m.canonical(data)).signature
        return m.canonical(dict(data, signature=b64encode(signature).decode("ascii")))

    def test_only_pages_then_download(self):
        self.network.side_effect = [Response(self.raw), Response(self.package, self.asset["browser_download_url"])]
        info = releases.release_info()
        self.assertEqual(self.network.call_count, 1)
        req = self.network.call_args.args[0]
        self.assertEqual(req.full_url, m.MANIFEST_URL)
        self.assertFalse(req.has_header("Authorization"))
        self.assertEqual(info["order"], 1)
        self.assertIn("Ed25519", info["source"])
        self.assertEqual(info["notes"], self.release["body"])
        self.assertEqual(info["asset"], self.asset)
        with tempfile.TemporaryDirectory() as directory:
            folder, digest = releases.stage_update(info, lambda _: None, Path(directory) / releases.EXE_NAME)
            with folder:
                self.assertEqual(digest, sha256(b"example").hexdigest())
        self.assertEqual(self.network.call_args.args[0].full_url, self.asset["browser_download_url"])

    def test_current_and_older_releases_cannot_install(self):
        for version, order in [("1.5.2", 0), ("1.6.0", -1)]:
            with self.subTest(version=version), patch.object(releases, "APP_VERSION", version):
                self.network.return_value = Response(self.raw)
                info = releases.release_info()
                self.assertEqual(info["order"], order)
                with self.assertRaises(CheckinError):
                    releases.stage_update(info, None, None)

    def test_reject_forgery_duplicate_keys_invalid_json_and_oversize(self):
        forged = json.loads(self.raw)
        forged["notes"] += "!"
        altered = json.loads(self.raw)
        altered["asset"]["digest"] = "sha256:" + "0" * 64
        for raw in (m.canonical(forged), m.canonical(altered), self.raw.replace(b"1.5.2", b"1.5.3"),
                    b'{"tag":"v1.5.2",' + self.raw[1:], self.raw + b" " * m.MAX_MANIFEST,
                    b"{}", b"[]", b"\xff", b'{"signature":1}', b"[" * 1500):
            with self.assertRaises(ValueError):
                m.verify_manifest(raw)
        with self.assertRaises(ValueError):
            signed_manifest(self.release, SigningKey.generate())

    def test_signed_but_outside_policy(self):
        data = m.verify_manifest(self.raw)
        self.assertEqual(data["repo"], GITHUB_REPO)
        for values in (dict(repo="other/repo"), dict(schema="other"), dict(tag="v2.0.0-beta"),
                       dict(issued_at=int(time.time()) + 600), dict(issued_at=int(time.time()) - m.MAX_AGE - 1),
                       dict(notes=10), dict(asset=dict(self.asset, size=True)), dict(asset=dict(self.asset, size=0)),
                       dict(asset=dict(self.asset, size=m.MAX_ZIP + 1)), dict(asset=dict(self.asset, digest="bad")),
                       dict(asset=dict(self.asset, browser_download_url=m.download_url("v1.5.1"))),
                       dict(asset=dict(self.asset, browser_download_url="https://example.invalid/x"))):
            with self.subTest(values=values), self.assertRaises(ValueError):
                m.verify_manifest(self.sign(dict(data, **values)))

    def test_signing_requires_stable_published_release_and_unique_asset(self):
        for change in (dict(draft=True), dict(prerelease=True), dict(published_at=None),
                       dict(assets=[]), dict(assets=[self.asset, self.asset]),
                       dict(assets=[dict(self.asset, state="starter")]), dict(assets=[dict(self.asset, digest=None)])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                signed_manifest(dict(self.release, **change), self.key)
        raw = signed_manifest(dict(self.release, body="X" * 5001), self.key)
        self.assertEqual(len(m.verify_manifest(raw)["notes"]), m.MAX_NOTES)

    def test_invalid_manifest_falls_back_to_independent_release(self):
        for response in (Response(self.raw.replace(b"1.5.2", b"9.9.9")),
                         Response(self.raw, "https://other.invalid/latest.json"), Response(b"<html>404</html>")):
            api = dict(self.release, body="API 内容", assets=[dict(self.asset, digest=None)])
            self.network.side_effect = [response, Response(m.canonical(api), m.RELEASE_API)]
            info = releases.release_info()
            self.assertEqual(self.network.call_args.args[0].full_url, m.RELEASE_API)
            self.assertEqual(info["tag"], "v1.5.2")
            self.assertEqual(info["notes"], "API 内容")
            self.assertIsNone(info["asset"])
