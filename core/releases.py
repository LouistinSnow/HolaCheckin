"""正式版更新。只接受指定仓库中与版本匹配且具有 SHA-256 摘要的 Windows 压缩包。"""

import base64
from hashlib import file_digest, sha256
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4
import zipfile

import certifi

from core.settings import (
    APP_NAME,
    APP_VERSION,
    GITHUB_REPO,
    GITHUB_URL,
    CheckinError,
    FROZEN,
    get_option,
    set_option,
)
from core.scheduler import ps_literal
from core.update_manifest import (
    MANIFEST_URL, MAX_MANIFEST, MAX_NOTES, MAX_ZIP, RELEASE_API, ZIP_NAME,
    download_url, valid_asset, verify_manifest,
)

EXE_NAME = "HolaCheckin.exe"


def github_tls_context():
    """保留系统信任的证书，并为更新请求补齐部分 Windows 环境缺少的公共根证书。"""
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    context.set_alpn_protocols(["http/1.1"])
    return context


def _open_github(request, timeout):
    """只为 GitHub 更新连接设置验证上下文，不改变签到和农场的网络设置。"""
    return urlopen(request, timeout=timeout, context=github_tls_context())


def release_version(tag):
    """解析正式发布标签。tag 为标量字符串，返回无量纲的三段版本号元组。"""
    match = re.fullmatch(r"[vV]?([0-9]+)\.([0-9]+)\.([0-9]+)(?:\+[A-Za-z0-9.-]+)?", tag)
    if match is None:
        raise CheckinError("GitHub 发布标签无法与本机版本比较。")
    return tuple(map(int, match.groups()))


def network_reason(error):
    """输入 error 为一次发布检查的网络异常。输出无单位中文原因，不展示代理地址或凭据。"""
    if isinstance(error, HTTPError):
        if error.code == 429 or (error.code == 403 and error.headers.get("X-RateLimit-Remaining") == "0"):
            return f"请求额度已用尽（HTTP {error.code}）"
        return f"HTTP {error.code}"
    cause = error.reason if isinstance(error, URLError) else error
    if isinstance(cause, ssl.SSLCertVerificationError):
        code = getattr(cause, "verify_code", None)
        if code in (2, 20, 21):
            return f"HTTPS 证书链不完整（错误 {code}），请检查系统根证书和网络代理"
        if code in (9, 10):
            return "HTTPS 证书不在有效期内，请检查系统日期和时间"
        if code == 62:
            return "HTTPS 证书与域名不匹配，请检查网络代理和 DNS 设置"
        return "HTTPS 证书验证失败，请检查系统证书和网络代理"
    if isinstance(cause, socket.gaierror):
        return "域名解析失败"
    if isinstance(cause, TimeoutError):
        return "连接超时"
    if isinstance(cause, ValueError):
        return "未返回有效的发布数据"
    if isinstance(cause, PermissionError):
        return "网络连接被系统拒绝"
    if isinstance(cause, ConnectionError):
        return "连接被拒绝或中断"
    return "网络请求失败，请检查网络或代理设置"


def latest_github_release():
    """读取 GitHub 最新正式发布。无输入，返回（标签字符串、相对本机的版本顺序）或 None，均无单位。"""
    # 仓库的最新发布链接会转到正式版标签，也可在公开 REST API 额度耗尽时使用。
    request = Request(
        GITHUB_URL + "/releases/latest",
        method="GET",
        headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}", "Cache-Control": "no-cache"},
    )
    try:
        # 只读取 GET 的最终跳转地址，兼容拒绝 HEAD 的网关，不下载网页正文。
        with _open_github(request, timeout=12) as response:
            location = urlsplit(response.geturl())
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise CheckinError(network_reason(exc)) from None
    release_path = f"/{GITHUB_REPO}/releases"
    if location.scheme != "https" or location.hostname != "github.com":
        raise CheckinError("无法识别 GitHub 发布地址。")
    if location.path.rstrip("/").casefold() == release_path.casefold():
        return None
    prefix = release_path + "/tag/"
    if not location.path.casefold().startswith(prefix.casefold()):
        raise CheckinError("无法识别 GitHub 发布地址。")
    tag = unquote(location.path[len(prefix) :].rstrip("/"))
    local, remote = release_version(APP_VERSION), release_version(tag)
    return tag, (remote > local) - (remote < local)


def options():
    """无输入。返回四个无单位布尔偏好，依次为启动、定期检查、自动下载、退出安装。"""
    return tuple(
        get_option("Update" + key, default) == "1"
        for key, default in (("Startup", "1"), ("Regular", "1"), ("Download", "0"), ("OnExit", "0"))
    )


def save_options(flags):
    """输入 flags 为启动、定期、下载及退出安装四个布尔选择，无单位。无返回值。"""
    for key, flag in zip(("Startup", "Regular", "Download", "OnExit"), flags):
        set_option("Update" + key, "1" if flag else "0")


def release_info():
    """优先使用验签后的静态清单。失败时独立查询 GitHub，绝不复用清单中的字段。"""
    request = Request(MANIFEST_URL, headers={"User-Agent": f"HolaCheckin/{APP_VERSION}", "Cache-Control": "no-cache"})
    try:
        with _open_github(request, timeout=5) as response:
            if response.geturl() != MANIFEST_URL:
                raise ValueError("清单地址异常")
            data = verify_manifest(response.read(MAX_MANIFEST + 1))
        return _info(data["tag"], data["notes"], data["asset"], "GitHub Pages · Ed25519 签名已验证")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        reason = network_reason(exc)
    try:
        return _github_release()
    except CheckinError as exc:
        if reason in str(exc):
            raise CheckinError(f"更新清单不可用。{exc}") from None
        raise CheckinError(f"更新清单不可用，{reason}。{exc}") from None


def _info(tag, notes, asset, source):
    version, local = release_version(tag), release_version(APP_VERSION)
    return dict(tag=tag, order=(version > local) - (version < local), notes=notes, asset=asset, source=source)


def _github_release():
    """API 只信任正式附件摘要。发布页仅能提供版本提示。"""
    req = Request(
        RELEASE_API,
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"HolaCheckin/{APP_VERSION}"},
    )
    try:
        with _open_github(req, timeout=10) as response:
            if response.geturl() != RELEASE_API:
                raise ValueError("发布接口地址异常")
            data = json.loads(response.read(1_000_000))
        if not isinstance(data, dict) or not isinstance(data.get("tag_name"), str):
            raise ValueError("缺少正式发布标签")
    except (OSError, ValueError, RecursionError, http.client.HTTPException) as exc:
        # 接口限流时改用公开发布页。只有取到官方摘要后才能安装。
        api_error = network_reason(exc)
        try:
            result = latest_github_release()
        except CheckinError as page_error:
            if api_error == str(page_error):
                raise CheckinError(f"GitHub API 和发布页均无法访问。\n{api_error}。") from None
            raise CheckinError(f"GitHub API 请求失败，{api_error}。发布页请求失败，{page_error}。") from None
        if not result:
            return None
        notes = f"已通过 GitHub 发布页确认版本 {result[0]}。GitHub API 请求失败，{api_error}。"
        if result[1] > 0:
            notes += "请稍后重新检查，取得官方 SHA-256 摘要后即可在应用内更新。"
        return {"tag": result[0], "order": result[1], "notes": notes, "asset": None, "source": "GitHub 发布页 · 仅提示版本"}
    if data.get("prerelease") or data.get("draft"):
        return None
    tag = data["tag_name"]
    assets = [a for a in data.get("assets") or [] if valid_asset(a, tag)]
    asset = assets[0] if len(assets) == 1 else None
    return _info(tag, (data.get("body") or "")[:MAX_NOTES], asset, "GitHub API · 备用通道")


def stage_update(info, notify, target):
    """输入 info 为正式发布信息、notify 为进度百分比回调、target 为原程序路径。输出临时目录对象与新 EXE 摘要。"""
    asset = info["asset"]
    if not asset or release_version(info["tag"]) <= release_version(APP_VERSION):
        raise CheckinError("没有可验证的新版本。")
    size = int(asset["size"])
    if size > MAX_ZIP:
        raise CheckinError("更新包超出 150 MB，已停止自动下载。")
    if size <= 0:
        raise CheckinError("更新包大小无效。")
    folder = TemporaryDirectory(prefix=".hola-update-", dir=target.parent)
    try:
        path = Path(folder.name)
        archive = path / ZIP_NAME
        digest = sha256()
        url = download_url(info["tag"])
        req = Request(url, headers={"User-Agent": f"HolaCheckin/{APP_VERSION}"})
        with _open_github(req, timeout=25) as response, archive.open("xb") as output:
            final = urlsplit(response.geturl())
            if final.scheme != "https" or not (
                final.hostname == "github.com" or final.hostname.endswith(".githubusercontent.com")
            ):
                raise CheckinError("更新源异常，已停止安装。")
            while chunk := response.read(256 * 1024):
                output.write(chunk)
                digest.update(chunk)
                if output.tell() > size:
                    raise CheckinError("下载大小与正式发布不符。")
                notify(output.tell() * 100 // max(1, size))
        if archive.stat().st_size != size or "sha256:" + digest.hexdigest() != asset["digest"]:
            raise CheckinError("更新包完整性校验失败，原程序未改动。")
        # 仅提取指定主程序，不允许压缩包决定本地写入路径。
        with zipfile.ZipFile(archive) as package:
            members = [item for item in package.infolist() if item.filename == EXE_NAME]
            if len(members) != 1 or members[0].file_size > 250 * 1024**2:
                raise CheckinError("压缩包中缺少唯一的 HolaCheckin.exe。")
            with package.open(members[0]) as source, (path / EXE_NAME).open("xb") as dest:
                shutil.copyfileobj(source, dest)
        archive.unlink()
        with (path / EXE_NAME).open("rb") as source:
            return folder, file_digest(source, "sha256").hexdigest()
    except (URLError, ssl.SSLCertVerificationError) as exc:
        folder.cleanup()
        raise CheckinError(f"更新包下载失败，{network_reason(exc)}。") from None
    except Exception:
        folder.cleanup()
        raise


def start_install(staged):
    """输入 staged 为同盘临时目录及 EXE 摘要。等待当前程序退出再替换，启动失败恢复原文件，无返回值。"""
    if not FROZEN:
        raise CheckinError("源码版请通过发布页更新，不会覆盖本地源文件。")
    folder, digest = staged
    script = install_script(Path(sys.executable), Path(folder.name), digest)
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    subprocess.Popen(
        [str(exe), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    # 目录由更新进程接管，主程序退出时不应提前删除待替换文件。
    folder._finalizer.detach()


def install_script(original, path, digest):
    """输入 original 为原程序路径、path 为同盘暂存目录、digest 为 EXE 的 SHA-256 值。返回 PowerShell 脚本文本，无单位。"""
    signal = uuid4().hex
    # 使用当前用户权限在原目录替换；保留原文件名，任务计划中的路径保持不变。
    return (
        f"""
$ErrorActionPreference='Stop'
$original={ps_literal(original)}
$new={ps_literal(path/EXE_NAME)}
$backup={ps_literal(path/"previous.exe")}
$dir={ps_literal(path)}
$ready={ps_literal(path/("ready-"+signal))}
$expected={ps_literal(digest)}
$env:HOLA_RESTART_ID={ps_literal(path.name+"|"+signal)}
$env:PYINSTALLER_RESET_ENVIRONMENT='1'
Wait-Process -Id {os.getpid()} -ErrorAction SilentlyContinue
"""
        + r"""
# 在后台 PowerShell 5.1 中，Shell 启动可能阻塞，导致下面的启动超时和回退逻辑无法执行。
function Start-HolaCheckinApplication {
    $start = [System.Diagnostics.ProcessStartInfo]::new($original)
    $start.WorkingDirectory = [IO.Path]::GetDirectoryName($original)
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    return [System.Diagnostics.Process]::Start($start)
}
try {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $source = [IO.File]::OpenRead($new)
    try { $hash = [BitConverter]::ToString($sha.ComputeHash($source)).Replace('-','') }
    finally { $source.Dispose(); $sha.Dispose() }
    if ($hash -ne $expected) {throw 'Hash mismatch'}
    for ($i=0; $i -lt 30; $i++) {
        try { [IO.File]::Replace($new,$original,$backup); break }
        catch { if ($i -eq 29) {throw}; Start-Sleep -Milliseconds 500 }
    }
    $proc=Start-HolaCheckinApplication
    for ($i=0; $i -lt 180; $i++) {
        if ([IO.File]::Exists($ready)) { break }
        if ($proc.HasExited) {throw 'Startup failed'}
        Start-Sleep -Milliseconds 500
    }
    if (!([IO.File]::Exists($ready))) {throw 'Startup timed out'}
    [IO.File]::Delete($backup)
} catch {
    if ([IO.File]::Exists($backup)) {
        if ($proc -and !$proc.HasExited) {
            Add-Type -AssemblyName System.Windows.Forms
            [System.Windows.Forms.MessageBox]::Show("启动未确认，原版已保留在 $backup。","Hola")
            exit 1
        }
        [IO.File]::Replace($backup,$original,$new)
    }
    $env:HOLA_RESTART_ID=''
    $env:HOLA_UPDATE_FAILED='1'
    [void](Start-HolaCheckinApplication)
}
[IO.File]::Delete($ready)
[IO.File]::Delete($new)
[IO.Directory]::Delete($dir,$false)
"""
    )


def acknowledge_install():
    """无输入。向更新进程报告新版窗口已完成初始化，返回是否已回退的布尔值。"""
    value = os.environ.pop("HOLA_RESTART_ID", "")
    if FROZEN and re.fullmatch(r"\.hola-update-[\w-]+\|[0-9a-f]{32}", value):
        directory, token = value.split("|")
        (Path(sys.executable).parent / directory / ("ready-" + token)).touch()
    return bool(os.environ.pop("HOLA_UPDATE_FAILED", ""))
