# Hola

面向 Hola OpenAPI 的 Windows 桌面应用。可以为选定日期安排早晚签到，按时间段随机抽取时刻，批量补签、核对原单，查看果果余额与收支流水，并管理果果农场。

## 打开和配置

1. 使用构建好的 `HolaCheckin.exe` 时直接双击。使用源码时，安装带 Tkinter 的 Python 3.11 或更新版本，然后双击 `HolaCheckin.pyw`。
2. 点击 **设置站点**，填写你的 Hola 服务基址。HTTP 和 HTTPS 均可使用。HTTP 请求会明文传输令牌。
3. 点击 **设置令牌**。签到和补签需要令牌的 `checkin` 权限及已绑定的签到账号。余额、收支和每日耕种需要 `fruit` 权限。农场操作需要 `farm` 模块读写权限。

所有签到和账单日期按北京时间（UTC+8）显示。定时签到使用 Windows 任务计划程序。执行时保持 Windows 用户登录、电脑开机并联网。补签在你确认金额后提交。

应用启动时会自动查询果果余额，并对照 GitHub 正式发布标签检查更新。窗口中站点下方的仓库地址和版本状态可打开对应页面。[GitHub 仓库](https://github.com/LouistinSnow/HolaCheckin)

应用内的 **使用说明** 介绍日历选择、勾选启用、整单补签及原单核对。[使用说明](HolaCheckin-使用说明.txt)

## 果果农场

先在 Hola 网页开通农场，再在桌面应用中打开 **果果农场** 并点击 **刷新农场**。选择 **订单交付** 或 **指定作物**，按需启用自动喂狗和邻居采摘，再保存设置。选择地块后可手动开垦或升级。后台每分钟检查是否到期，电脑开机、联网且当前 Windows 用户登录时可以关闭应用窗口。

点击 **查询邻居**，按名称搜索或翻页。选中邻居后点击 **查看地块**，可查看作物、成熟时间、保护结束时间和可采数量。

## Agent 和命令行

在 Windows 上用 Python 执行源码，查看可用命令。

```powershell
py -3.11 hola_checkin.py --help
```

`plan` 创建签到草稿，`enable-day` 启用指定日期，`list` 查询计划，`archive` 把已签到的排程移入历史排程。`makeup-preview` 和 `makeup-quote` 试算，`makeup-confirm` 按确认金额提交。`wallet` 查询余额，`statement` 查询流水，`cultivate` 提交今日耕种，`farm-status` 读取农场和自动设置。命令行沿用本机保存的站点和令牌。首次配置也可通过用户环境变量 `HOLA_API_URL` 和 `HOLA_API_TOKEN` 提供。

## 构建 Windows EXE

上传此目录作为仓库根目录后，可在 GitHub 的 **Actions → Build Windows EXE → Run workflow** 手动构建。在这次运行的 **Artifacts** 下载 `HolaCheckin-Windows`。解压后双击 `HolaCheckin.exe`。

发布时，`hola_checkin.py` 中的 `APP_VERSION` 对应 GitHub 正式 Release 的 `vX.Y.Z` 标签。

也可以在 Windows 本机运行以下命令。产物在 `dist\HolaCheckin.exe`。[PyInstaller 用法](https://pyinstaller.org/en/stable/usage.html)

```powershell
py -3.11 -m pip install "PyInstaller==6.22.3"
py -3.11 -m PyInstaller --noconfirm --clean --onefile --windowed --name HolaCheckin --icon "Hola.ico" --add-data "Hola.ico:." --add-data "HolaCheckin-使用说明.txt:." hola_checkin.py
```

## 本地数据

站点、令牌和界面偏好按 Windows 用户保存。源码版的计划数据库位于源码目录，独立 EXE 的计划数据库位于 `%LOCALAPPDATA%\HolaCheckin`。首次保存计划时创建数据库。发布目录的 Git 忽略规则涵盖本地数据库、接口导出、环境文件和打包输出。
