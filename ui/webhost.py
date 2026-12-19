"""Windows WebView2 子窗口。在源码环境按需编译，单文件程序内置编译好的组件。"""

from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
BINARY = "HolaView.exe"


def host_path():
    if getattr(sys, "frozen", False):
        return HERE / "host" / BINARY
    return HERE.parent / ".stage" / "host" / BINARY


def build_host():
    exe = host_path()
    if getattr(sys, "frozen", False):
        return exe
    # 仅用 pywebview 分发的微软 SDK 文件，不把 Python 对象或运行时暴露给网站。
    lib = Path(find_spec("webview").origin).parent / "lib"
    source = HERE / "HolaView.cs"
    session = HERE / "session.js"
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    refs = [lib / f"Microsoft.Web.WebView2.{name}.dll" for name in ("WinForms", "Core")]
    files = [*refs, lib / "runtimes/win-x64/native/WebView2Loader.dll"]
    if (exe.is_file() and all((exe.parent / f.name).is_file() for f in files)
            and all(f.stat().st_mtime <= exe.stat().st_mtime for f in [source, session, *files])):
        return exe
    exe.parent.mkdir(exist_ok=True, parents=True)
    for f in files:
        shutil.copy2(f, exe.parent)
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    "/codepage:65001", "/reference:System.Web.Extensions.dll", f"/resource:{session},session.js",
                    *["/reference:" + str(ref) for ref in refs], "/out:" + str(exe), str(source)],
                   check=True, creationflags=subprocess.CREATE_NO_WINDOW, capture_output=sys.stdout is None)
    return exe


if __name__ == "__main__":
    print(build_host())
