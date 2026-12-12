# HolaCheckin 1.3.1

Windows 桌面应用，支持即时和定时签到、历史补签、果果账户、手动农场与自动托管。日期和时间统一使用北京时间（UTC+8）。

## 使用

解压 GitHub 正式版附件 `HolaCheckin-Windows.zip`，把 `HolaCheckin.exe` 放到长期可写的位置。从旧版本手动升级时请先关闭旧窗口，旧版后台任务依赖原路径，需用新版替换原路径的程序。切勿同时运行两份不同位置的旧版与新版托管任务。

在「设置」里依次设置站点、令牌。建议使用 HTTPS。普通签到需要 checkin 读写权限及已绑定账号。钱包需要 fruit 权限，农场需要 farm 读写权限。账户数据按站点及账号区分。版本升级不会主动删除旧版使用的 Windows 用户环境变量。

- 在「定时签到」点击「立即打卡」可查看报价，确认后按服务器当前时间提交。也可创建多日早晚草稿再勾选启用。
- 「历史补签」可单独开关早签和晚签，关闭的时段保留原值。两页的时钟按钮均可并排滚动选择起止时分秒。
- 「果果农场」支持地块、订单、仓库、种子商店、邻居和操作记录。在「托管设置」选「订单交付」，可开启「剩余空地自动种植」并选择作物。订单优先，空地作物成熟后自动收获、出售可售部分并重种。开启前请留意自动购种会消耗果果。旧配置默认关闭此项。
- 「果果账户」提供余额、每日耕种和收支流水。令牌可选授予 `profile` 和 `shop` 读取权限，分别用于用户名与头像、当前卡面和装扮名称。桌面端按款式标识绘制本地样式，可能与网页不同。缺少这些权限时仍可使用原有钱包功能。

支持 Windows 高 DPI 显示。底栏长消息点「查看详情」即可阅读、复制全文。农场页的「恢复托管」将重新注册当前程序的 Windows 后台任务，保留已暂停状态直至用户确认。点击农场标题旁的状态查看最近巡查结果。

1.3.1 修复了部分 Windows 环境下 GitHub 证书链不完整导致的更新检查失败。查询版本和下载更新包时，在系统信任库的基础上加载随程序提供的 `certifi` 根证书，保留 HTTPS 证书和域名校验。GitHub 更新 API 不可用时会通过正式发布页面核对版本，缺少官方摘要时暂停下载。

详见 [使用说明](HolaCheckin-使用说明.txt)。定时任务需要当前 Windows 用户保持登录、电脑开机并联网。

## 源码和验证

使用带 Tkinter 的 Python 3.11 或 3.12。在项目根目录运行下列命令。源码运行时，计划库在脚本目录。EXE 的计划库位于 `%LOCALAPPDATA%\HolaCheckin`。两者相互独立。

```powershell
python -m pip install -r requirements.txt
python -B -m unittest discover -s tests
python -B hola_checkin.py --help
python -B hola_checkin.py
```

也可双击 HolaCheckin.pyw。命令行保留 plan、edit、enable、enable-day、list、archive、cancel、redraw、makeup-preview、makeup-quote、makeup-confirm、retry、retry-makeup、wallet、statement、cultivate 和 farm-status。首次配置可同时设置 HOLA_API_URL 与 HOLA_API_TOKEN。图形界面按完整站点路径保存令牌。

## Windows 构建与发布

在已安装上述依赖的环境中运行以下命令。

```powershell
python -m pip install "PyInstaller==6.22.3"
./build.ps1
```

脚本先做离线测试，再生成 `dist/HolaCheckin.exe` 和 `dist/HolaCheckin-Windows.zip`，对 EXE 运行包含证书加载的离线自检，并打印 ZIP 的 SHA-256。GitHub Actions 可手动构建，推送版本标签也会构建。工作流只上传构建产物。

可选的联网自检命令为 `HolaCheckin.exe --self-test --check-updates`。它只查询公开发布信息，不访问账户或安装更新。退出码 0 表示取得带 SHA-256 摘要的正式附件信息，1 表示查询失败，2 表示未获取到可校验的附件。

发布时保持 `core/settings.py` 中的 APP_VERSION 与正式标签 vX.Y.Z 相同，把 ZIP 直接作为同名 Release 附件上传。压缩包根目录仅需 HolaCheckin.exe。更新程序读取正式 Release 的 SHA-256 摘要，缺少校验信息则停止安装。建议启用 GitHub 不可变发布。更新会等待当前窗口操作结束，在原位置替换，启动失败时尝试恢复原版。源码版只提供版本提示。

## 模块

- core 负责配置、数据库迁移、网络会话、签到、农场、任务计划与更新。
- ui 负责主界面、日期与时间选择、可视化地块、账户、更新提示。
- tests 使用模拟账号、模拟回执和内存数据库，覆盖切站、打卡、补签、农场和更新包校验。
