// 在 Tk 页内托管两个独立的 WebView2 控件。只有本地页面连接消息请求管道。
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using System.Web.Script.Serialization;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

sealed class HolaView : Form {
    [DllImport("user32.dll")] static extern IntPtr SetParent(IntPtr child, IntPtr parent);
    [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr hwnd, out System.Drawing.Rectangle rect);
    [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 12000000 };
    readonly IntPtr parent;
    readonly string folder, storage;
    const string Local = "https://hola-ui.invalid/messages/index.html";
    WebView2 local, site;
    Panel login;
    Label hint;
    string origin, expected;
    readonly Dictionary<string, string> pending = new Dictionary<string, string>();
    bool signedIn;
    string packetId, receiptId;
    static readonly string SessionScript = ReadSessionScript();

    static string ReadSessionScript() {
        using (var reader = new StreamReader(typeof(HolaView).Assembly.GetManifestResourceStream("session.js")))
            return reader.ReadToEnd();
    }

    [STAThread]
    static void Main(string[] args) {
        if (args.Length != 3) return;
        Console.SetIn(new StreamReader(Console.OpenStandardInput(), Encoding.UTF8));
        Console.SetOut(new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true });
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch (EntryPointNotFoundException) {}
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);
        try {
            using (var form = new HolaView(new IntPtr(long.Parse(args[0])), args[1], args[2])) {
                form.Show();
                form.FormClosed += (s,e) => Application.ExitThread();
                Application.Run();
            }
        } catch (Exception e) { Fail(e); }
    }

    static void Fail(Exception e) {
        Console.Error.WriteLine(e.GetType().Name + " " + e.HResult);
        Console.WriteLine("{\"event\":\"failed\"}");
    }

    HolaView(IntPtr hwnd, string path, string data) {
        parent = hwnd; folder = path; storage = data;
        TopLevel = false;
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        AutoScaleMode = AutoScaleMode.None;
        SetParent(Handle, parent);
        Fit();
        Shown += Start;
    }

    void Fit() {
        System.Drawing.Rectangle r;
        if (GetClientRect(parent, out r)) Bounds = r;
        else Close();
    }

    WebView2 Browser(Control panel, string name) {
        var view = new WebView2 { Dock = DockStyle.Fill };
        view.CreationProperties = new CoreWebView2CreationProperties {
            UserDataFolder = Path.Combine(storage, name), IsInPrivateModeEnabled = true
        };
        panel.Controls.Add(view);
        return view;
    }

    async System.Threading.Tasks.Task Configure(WebView2 view) {
        await view.EnsureCoreWebView2Async(null);
        var core = view.CoreWebView2;
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.IsPasswordAutosaveEnabled = false;
        core.Settings.IsGeneralAutofillEnabled = false;
        core.Settings.AreBrowserAcceleratorKeysEnabled = false;
        core.Settings.AreDefaultContextMenusEnabled = false;
        core.Settings.IsStatusBarEnabled = false;
        core.NewWindowRequested += (s,e) => e.Handled = true;
        core.DownloadStarting += (s,e) => e.Cancel = true;
        core.PermissionRequested += (s,e) => e.State = CoreWebView2PermissionState.Deny;
        core.ProcessFailed += (s,e) => {
            if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited ||
                e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited) Close();
        };
    }

    async void Start(object sender, EventArgs args) {
        try {
            local = Browser(this, "ui");
            await Configure(local);
            if (IsDisposed) return;
            var core = local.CoreWebView2;
            core.SetVirtualHostNameToFolderMapping("hola-ui.invalid", folder, CoreWebView2HostResourceAccessKind.Deny);
            core.NavigationStarting += (s,e) => e.Cancel = e.Uri != Local;
            core.WebMessageReceived += (s,e) => {
                if (e.Source == Local) Console.WriteLine(e.WebMessageAsJson);
            };
            core.NavigationCompleted += (s,e) => { if (!e.IsSuccess) Close(); };
            new Thread(ReadCommands) { IsBackground = true }.Start();
            core.Navigate(Local);
        } catch (Exception ex) { Fail(ex); Close(); }
    }

    void ReadCommands() {
        try {
            string line;
            while ((line = Console.ReadLine()) != null) {
                string data = line;
                BeginInvoke((Action)(() => Command(data)));
            }
            BeginInvoke((Action)Close);
        } catch (InvalidOperationException) {}
    }

    void Post(object value) {
        local.CoreWebView2.PostWebMessageAsJson(json.Serialize(value));
    }

    async void Command(string line) {
        try {
            var cmd = json.Deserialize<Dictionary<string, object>>(line);
            switch ((string)cmd["op"]) {
                case "fit": Fit(); break;
                case "show": Visible = (bool)cmd["visible"]; Fit(); break;
                case "signin":
                    origin = (string)cmd["origin"]; expected = (string)cmd["user"];
                    await ShowLogin((string)cmd["id"]); break;
                case "signout":
                    EndLogin();
                    Post(new { id = cmd["id"], data = true }); break;
                case "packet":
                    packetId = (string)cmd["id"];
                    if (!signedIn || site == null || !SameSite(site.CoreWebView2.Source)
                            || origin != (string)cmd["origin"] || expected != (string)cmd["user"]) {
                        Post(new { id = packetId, error = "请先用当前账号登录站点，再确认红包。", login = true });
                        PacketDone(false);
                    } else Fetch(packetId, (string)cmd["path"], true, cmd["body"]);
                    break;
                case "checkinReceipt":
                    string requestId = (string)cmd["id"];
                    string operation = (string)cmd["operation"];
                    if (!signedIn || site == null || receiptId != null || !SameSite(site.CoreWebView2.Source)
                            || origin != (string)cmd["origin"] || expected != (string)cmd["user"]
                            || !System.Text.RegularExpressions.Regex.IsMatch(operation, @"\A[A-Za-z0-9_-]{1,120}\z")) {
                        Console.WriteLine(json.Serialize(new { eventName = "receipt", id = requestId, status = "401" }));
                        break;
                    }
                    receiptId = requestId;
                    Fetch(requestId, "/api/checkin/requests/" + operation);
                    break;
                case "profiles":
                    if (!signedIn) Post(new {id = cmd["id"], error = "请先登录站点查看通讯录。", login = true});
                    else Fetch((string)cmd["id"], (string)cmd["path"]);
                    break;
                case "capture":
                    // 离线测试从宿主标准输入请求本地视图快照，网页无权调用此命令。
                    using (var stream = new MemoryStream()) {
                        await local.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, stream);
                        Console.WriteLine(json.Serialize(new {shot = Convert.ToBase64String(stream.ToArray())}));
                    }
                    break;
                case "post": Post(cmd["value"]); break;
            }
        } catch (Exception ex) { Fail(ex); Close(); }
    }

    void EndLogin() {
        if (receiptId != null) ReceiptDone(null, "401");
        signedIn = false;
        pending.Clear();
        if (login != null) login.Dispose();
        site = null; login = null;
    }

    async System.Threading.Tasks.Task ShowLogin(string id) {
        EndLogin();
        login = new Panel { Dock = DockStyle.Fill };
        Controls.Add(login); login.BringToFront();
        var view = site = Browser(login, "site");
        var bar = new Panel { Dock = DockStyle.Top, Height = 52, Padding = new Padding(8) };
        var done = new Button { Dock = DockStyle.Right, Width = 130, Text = "完成登录", Enabled = false };
        var cancel = new Button { Dock = DockStyle.Right, Width = 90, Text = "取消" };
        hint = new Label { Dock = DockStyle.Fill, Text = "请在本站登录，随后点完成登录     " + origin,
                           TextAlign = System.Drawing.ContentAlignment.MiddleLeft, AutoEllipsis = true };
        bar.Controls.Add(hint); bar.Controls.Add(done); bar.Controls.Add(cancel);
        login.Controls.Add(bar);
        cancel.Click += (s,e) => { EndLogin(); Post(new {id, error = "已取消网页登录。", login = true}); };
        done.Click += (s,e) => { if (!signedIn) Fetch(id, ""); };
        await Configure(view);
        if (view != site) return;
        var core = view.CoreWebView2;
        core.NavigationStarting += (s,e) => {
            if (!e.Uri.StartsWith("https://", StringComparison.OrdinalIgnoreCase)) e.Cancel = true;
            else if (signedIn) e.Cancel = true;
            else { done.Enabled = false; hint.Text = "正在访问  " + new Uri(e.Uri).GetLeftPart(UriPartial.Authority); }
        };
        core.NavigationCompleted += (s,e) => {
            done.Enabled = e.IsSuccess && SameSite(core.Source);
            hint.Text = done.Enabled ? "登录后点击「完成登录」    " + origin : "请返回已配置的站点完成登录。";
        };
        core.WebMessageReceived += SiteResult;
        core.Navigate(origin + "/");
    }

    bool SameSite(string url) {
        Uri u;
        return Uri.TryCreate(url, UriKind.Absolute, out u) &&
            u.GetLeftPart(UriPartial.Authority) == new Uri(origin).GetLeftPart(UriPartial.Authority);
    }

    // 请求始终在登录控件的同源环境内发出。不导出 Cookie，不向网页登录控件传入个人令牌。
    void PacketDone(bool success) {
        Console.WriteLine(json.Serialize(new { @event = "packet", id = packetId, success }));
        packetId = null;
    }

    // 签到回执只发回桌面控制器，不传给聊天页面。
    void ReceiptDone(object data, string status) {
        Console.WriteLine(json.Serialize(new { eventName = "receipt", id = receiptId, data, status }));
        receiptId = null;
    }

    void Fetch(string id, string path, bool packet = false, object body = null) {
        var key = Guid.NewGuid().ToString("N");
        if (pending.ContainsValue(id)) return;
        pending.Add(key, id);
        var data = json.Serialize(new {key, origin, path, expected, packet, body});
        site.CoreWebView2.ExecuteScriptAsync("(" + SessionScript + ")(" + data + ")");
        var timer = new System.Windows.Forms.Timer { Interval = 20000 };
        timer.Tick += (s,e) => {
            timer.Dispose();
            if (!pending.Remove(key)) return;
            if (id == receiptId) { ReceiptDone(null, "timeout"); return; }
            if (packet) {
                Post(new {id, error = "红包结果未确认，请核对消息和流水，勿重复发送。"});
                PacketDone(false);
            } else SessionError(id, "查询超时，请确认站点登录状态。");
        };
        timer.Start();
    }

    void SessionError(string id, string message) {
        if (!signedIn) { hint.Text = message; return; }
        Post(new {id, error = message, login = true});
    }

    void SiteResult(object sender, CoreWebView2WebMessageReceivedEventArgs e) {
        if (site == null || !SameSite(e.Source)) return;
        Dictionary<string, object> res;
        try { res = json.Deserialize<Dictionary<string, object>>(e.WebMessageAsJson); }
        catch (Exception) { return; }
        string id;
        if (res == null || !res.ContainsKey("key") || !(res["key"] is string) ||
            !pending.TryGetValue((string)res["key"], out id)) return;
        pending.Remove((string)res["key"]);
        if (id == receiptId) {
            bool matched = signedIn && res.ContainsKey("user") && (res["user"] as string) == expected;
            if (matched && res.ContainsKey("data")) ReceiptDone(res["data"], "200");
            else ReceiptDone(null, res.ContainsKey("status") ? Convert.ToString(res["status"]) : "401");
        } else if (id == packetId) {
            bool success = res.ContainsKey("user") && (res["user"] as string) == expected && res.ContainsKey("data");
            if (success) Post(new {id, data = res["data"]});
            else {
                string status = res.ContainsKey("status") ? Convert.ToString(res["status"]) : "";
                string code = res.ContainsKey("code") ? res["code"] as string : null;
                bool needLogin = status == "401" || status == "403";
                string error = needLogin ? "请用与令牌一致的账号重新登录，然后再次确认。"
                    : status == "400" ? "红包条件已变化，请刷新会话后重新确认。"
                    : "红包结果未确认，请核对聊天和流水，勿重复发送。";
                Post(new {id, error, login = needLogin, code});
            }
            PacketDone(success);
        } else if (res.ContainsKey("status")) {
            if (signedIn && Convert.ToString(res["status"]) == "404")
                Post(new {id, error = "此成员不存在或已离开。"});
            else SessionError(id, "请在本站完成登录后重试。");
        } else if (!res.ContainsKey("user") || (res["user"] as string) != expected || !res.ContainsKey("data")) {
            SessionError(id, "网页与令牌账号不一致，请切换到同一个账号。");
        } else {
            if (!signedIn) {
                signedIn = true;
                login.Hide();
                local.Focus();
            }
            Post(new {id, data = res["data"]});
        }
    }
}
