"""离线模拟发布元数据及压缩包，禁止运行下载内容。"""

from hashlib import sha256
import io
import json
import os
import ssl
import subprocess
import sys
import base64
import unittest
from pathlib import Path
import tempfile
from urllib.error import HTTPError, URLError
from unittest import TestCase
from unittest.mock import Mock, patch
import zipfile

from core import releases as r
from core.settings import CheckinError


class Asset(io.BytesIO):
    def geturl(self):
        """无输入。返回一个模拟 GitHub 下载地址，无单位。"""
        return "https://release-assets.githubusercontent.com/sample"


class UpdateTests(TestCase):
    def setUp(self):
        """创建单个测试临时目录及内存模拟发布包。无输入，无返回值。"""
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.target = Path(tmp) / r.EXE_NAME
        self.target.write_bytes(b"old")
        self.payload = Asset()
        with zipfile.ZipFile(self.payload, "w") as data:
            data.writestr(r.EXE_NAME, b"new")
            data.writestr("../other.txt", b"never-extract")
        value = self.payload.getvalue()
        major, minor, patch_number = r.release_version(r.APP_VERSION)
        self.info = dict(
            tag=f"v{major}.{minor}.{patch_number+1}",
            asset=dict(size=len(value), digest="sha256:" + sha256(value).hexdigest()),
        )
        self.payload.seek(0)
        self.network = self.enterContext(patch.object(r, "urlopen", return_value=self.payload))

    def test_unpack_only_exe(self):
        """只解压允许的文件，校验期间旧程序不变。无输入，无返回值。"""
        events = []
        folder, digest = r.stage_update(self.info, events.append, self.target)
        self.addCleanup(folder.cleanup)
        self.assertEqual(events[-1], 100)
        self.assertEqual(digest, sha256(b"new").hexdigest())
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertFalse((self.target.parent / "other.txt").exists())

    def test_refuse_corrupt(self):
        """损坏或被替换的包必须保留旧程序。无输入，无返回值。"""
        self.info["asset"]["digest"] = "sha256:" + "0" * 64
        with self.assertRaises(CheckinError):
            r.stage_update(self.info, lambda n: None, self.target)
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_no_downgrade(self):
        """拒绝旧版本。无输入，无返回值。"""
        self.info["tag"] = "v1.1.1"
        with self.assertRaises(CheckinError):
            r.stage_update(self.info, lambda n: None, self.target)

    @unittest.skipUnless(os.name == "nt", "仅适用于 Windows")
    def test_swap_and_rollback(self):
        """用本机 Python 作为子进程，实际检查工作目录、启动信号和失败回退。"""
        probe = self.target.parent / "probe.py"
        probe.write_text("""
from pathlib import Path
import os
with Path('observed').open('ab') as report:
    report.write(Path('HolaCheckin.exe').read_bytes())
if os.environ.get('HOLA_UPDATE_FAILED') == '1':
    raise SystemExit()
folder, token = os.environ['HOLA_RESTART_ID'].split('|')
if os.environ['TEST_READY'] == '1':
    (Path(folder) / ('ready-' + token)).touch()
""", encoding="utf-8")
        for success in (True, False):
            with self.subTest(success=success):
                observed = self.target.parent / "observed"
                observed.write_bytes(b"")
                self.target.write_bytes(b"old")
                path = self.target.parent / ("更新 ' 成功" if success else "更新回退")
                path.mkdir()
                (path / r.EXE_NAME).write_bytes(b"new")
                script = r.install_script(self.target, path, sha256(b"new").hexdigest())
                # 不等待测试进程自身。两个可执行文件均为示例字节，只运行受控探针。
                script = script.replace(f"Wait-Process -Id {os.getpid()} -ErrorAction SilentlyContinue",
                                        f"$env:TEST_READY='{int(success)}'")
                script = script.replace("    $start.WorkingDirectory =",
                                        f"    $start.FileName = {r.ps_literal(sys.executable)}\n"
                                        "    $start.Arguments = '-I -S -B probe.py'\n    $start.WorkingDirectory =")
                script = script.replace("[void](Start-HolaCheckinApplication)",
                                        "[void](Start-HolaCheckinApplication).WaitForExit(10000)")
                encoded = base64.b64encode(script.encode("utf-16-le")).decode()
                result = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                    timeout=25,
                    capture_output=True,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.target.read_bytes(), b"new" if success else b"old")
                self.assertEqual(observed.read_bytes(), b"new" if success else b"newold")
                self.assertFalse(path.exists())

    def test_release_metadata(self):
        """仅允许有 GitHub 摘要的正式发布安装，无摘要时仍保留新版提示。无输入，无返回值。"""
        asset = dict(self.info["asset"], name=r.ZIP_NAME, state="uploaded",
                     browser_download_url=r.download_url(self.info["tag"]))
        data = dict(tag_name=self.info["tag"], assets=[asset], body="更新说明", draft=False, prerelease=False)

        def query():
            api = Asset(json.dumps(data).encode())
            api.geturl = lambda: r.RELEASE_API
            self.network.side_effect = [URLError(TimeoutError()), api]
            return r.release_info()

        info = query()
        self.assertEqual(info["asset"], asset)
        self.assertEqual(info["order"], 1)
        self.assertEqual(info["notes"], "更新说明")
        self.assertIn("GitHub API", info["source"])
        asset.pop("digest")
        self.assertIsNone(query()["asset"])
        data["prerelease"] = True
        self.assertIsNone(query())

    def test_rate_limit(self):
        """接口限流后可通过正式发布页提示版本，但不安装未能校验的压缩包。无输入，无返回值。"""
        self.network.side_effect = OSError("rate limit")
        with patch.object(r, "latest_github_release", return_value=(self.info["tag"], 1)):
            info = r.release_info()
        self.assertIsNone(info["asset"])
        self.assertEqual(info["order"], 1)
        with self.assertRaises(CheckinError):
            r.stage_update(info, lambda value: None, self.target)
        self.assertEqual(self.target.read_bytes(), b"old")

    def test_get_when_rate_limited(self):
        """模拟 API 返回限流和发布页重定向，验证 GET 可继续识别正式版。无输入，无返回值。"""
        page = Mock()
        page.__enter__ = Mock(return_value=page)
        page.__exit__ = Mock(return_value=False)
        page.geturl.return_value = r.GITHUB_URL + "/releases/tag/" + self.info["tag"]
        self.network.side_effect = [
            URLError(TimeoutError()),
            HTTPError("https://api.github.com", 403, "limit", {"X-RateLimit-Remaining": "0"}, None),
            page,
        ]
        result = r.release_info()
        self.assertEqual(result["tag"], self.info["tag"])
        self.assertIn("额度", result["notes"])
        self.assertEqual(self.network.call_args.args[0].get_method(), "GET")
        self.assertIsNone(result["asset"])

    def test_network_errors(self):
        """三条更新通道都失败时准确区分域名解析和超时。"""
        self.network.side_effect = [URLError(TimeoutError()), URLError(r.socket.gaierror()), URLError(TimeoutError())]
        with self.assertRaisesRegex(CheckinError, "域名解析.*连接超时"):
            r.release_info()

    def test_update_connections_load_roots_and_verify_hosts(self):
        """系统根证书为空时，查询、备用发布页和下载仍载入内置 CA 并校验域名。"""
        def empty_store():
            return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

        page = Asset()
        page.geturl = lambda: r.GITHUB_URL + "/releases/tag/" + self.info["tag"]
        self.network.side_effect = [URLError(TimeoutError()), URLError(TimeoutError()), page, self.payload]
        with patch.object(ssl, "create_default_context", side_effect=empty_store):
            self.assertIsNone(r.release_info()["asset"])
            folder, _ = r.stage_update(self.info, lambda _: None, self.target)
            self.addCleanup(folder.cleanup)
        calls = self.network.call_args_list
        self.assertEqual([call.kwargs["timeout"] for call in calls], [5, 10, 12, 25])
        for call in calls:
            ctx = call.kwargs["context"]
            self.assertGreater(ctx.cert_store_stats()["x509_ca"], 0)
            self.assertTrue(ctx.check_hostname)
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)

    def test_certificate_failure_reported_once_and_download_refused(self):
        cause = ssl.SSLCertVerificationError(1, "private-proxy.example")
        cause.verify_code = 2
        self.network.side_effect = URLError(cause)
        with self.assertRaises(CheckinError) as result:
            r.release_info()
        text = str(result.exception)
        self.assertEqual(text.count("证书链不完整"), 1)
        self.assertIn("错误 2", text)
        self.assertNotIn("private-proxy", text)
        with self.assertRaisesRegex(CheckinError, "更新包下载失败.*证书链不完整"):
            r.stage_update(self.info, lambda _: None, self.target)
        self.assertEqual(self.network.call_count, 4)
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_distinguish_certificate_problems(self):
        for code, hint in ((20, "证书链"), (9, "有效期"), (10, "有效期"), (62, "域名"), (18, "验证失败")):
            with self.subTest(code=code):
                cause = ssl.SSLCertVerificationError()
                cause.verify_code = code
                self.assertIn(hint, r.network_reason(URLError(cause)))
