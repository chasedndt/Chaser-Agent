// The Chaser overlay for Windows: one small window that stays with you in every app.
//
// It hosts the HUD page the local service already serves, in a WebView2 window this process owns.
// Owning the window is what makes the rest possible: always on top, four levels, a tray icon,
// global shortcuts, and leaving the overlay out of screenshots and screen shares.
//
// It holds no authority of its own. Approvals go through the page to the service, signed with the
// person's name, exactly as in the browser. The only thing it does by itself is Stop.
//
// Written for the C# 5 compiler that ships inside Windows, so building it needs no download.
// See docs/01_Product/Chaser-Agent-Desktop-Overlay.md.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.IO.Pipes;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyTitle("Chaser")]
[assembly: AssemblyProduct("Chaser Agent")]
[assembly: AssemblyCompany("ChaseOS Ltd.")]
[assembly: AssemblyDescription("The Chaser overlay for Windows")]
[assembly: AssemblyVersion("0.3.0.0")]

namespace Chaser.Overlay
{
    static class Native
    {
        public const int WM_HOTKEY = 0x0312, WM_DPICHANGED = 0x02E0, WM_DISPLAYCHANGE = 0x007E, WM_SETTINGCHANGE = 0x001A;
        public const int GWL_STYLE = -16, GWL_EXSTYLE = -20;
        public const long WS_CAPTION = 0x00C00000, WS_EX_TOOLWINDOW = 0x80, WS_EX_APPWINDOW = 0x40000, WS_EX_NOACTIVATE = 0x08000000;
        public const uint SWP_NOACTIVATE = 0x10, SWP_NOMOVE = 2, SWP_NOSIZE = 1, SWP_SHOWWINDOW = 0x40;
        public const uint WDA_NONE = 0, WDA_EXCLUDEFROMCAPTURE = 0x11;
        public static readonly IntPtr TOPMOST = new IntPtr(-1), NOTOPMOST = new IntPtr(-2);

        [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }

        public delegate void WinEvent(IntPtr hook, uint evt, IntPtr hwnd, int obj, int child, uint thread, uint time);
        public delegate bool EnumWindowsProc(IntPtr hwnd, IntPtr lParam);

        [DllImport("user32.dll", SetLastError = true)] public static extern bool RegisterHotKey(IntPtr hwnd, int id, uint mods, uint key);
        [DllImport("user32.dll")] public static extern bool UnregisterHotKey(IntPtr hwnd, int id);
        [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int w, int h, uint flags);
        [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hwnd, int how);
        [DllImport("user32.dll", SetLastError = true)] public static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint affinity);
        [DllImport("user32.dll")] public static extern bool GetWindowDisplayAffinity(IntPtr hwnd, out uint affinity);
        [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
        [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc callback, IntPtr lParam);
        [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hwnd);
        [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hwnd);
        [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hwnd, out RECT rect);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hwnd, StringBuilder text, int max);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr hwnd, StringBuilder text, int max);
        [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
        [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")] public static extern IntPtr GetWindowLongPtr(IntPtr hwnd, int index);
        [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW")] public static extern IntPtr SetWindowLongPtr(IntPtr hwnd, int index, IntPtr value);
        [DllImport("user32.dll")] public static extern short GetAsyncKeyState(int key);
        [DllImport("user32.dll")] public static extern void keybd_event(byte key, byte scan, uint flags, UIntPtr extra);
        [DllImport("user32.dll")] static extern bool SystemParametersInfo(uint what, uint size, ref int value, uint flags);
        [StructLayout(LayoutKind.Sequential)] struct LastInput { public uint Size, Time; }
        [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LastInput last);
        /// <summary>Milliseconds since anyone last touched the keyboard or the mouse.</summary>
        public static uint IdleFor() { var last = new LastInput { Size = 8 }; return GetLastInputInfo(ref last) ? unchecked((uint)Environment.TickCount - last.Time) : 0; }
        /// <summary>Windows' own "Animation effects" switch.</summary>
        public static bool Animates() { int on = 1; return !SystemParametersInfo(0x1042, 0, ref on, 0) || on != 0; }
        public static bool Down(int key) { return (GetAsyncKeyState(key) & 0x8000) != 0; }
        [DllImport("user32.dll")] public static extern IntPtr MonitorFromPoint(Point point, uint flags);
        [DllImport("user32.dll")] public static extern IntPtr SetWinEventHook(uint min, uint max, IntPtr module, WinEvent callback, uint pid, uint tid, uint flags);
        [DllImport("user32.dll")] public static extern bool UnhookWinEvent(IntPtr hook);
        [DllImport("user32.dll")] public static extern bool DestroyIcon(IntPtr icon);
        [DllImport("shcore.dll")] public static extern int GetDpiForMonitor(IntPtr monitor, int kind, out uint x, out uint y);
        [DllImport("shell32.dll")] public static extern int SHQueryUserNotificationState(out int state);
        [DllImport("dwmapi.dll")] public static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);
        [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, int attribute, out int value, int size);
        [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, int attribute, out RECT value, int size);
    }

    /// <summary>What was asked for on the command line, or found beside the program in a portable copy.</summary>
    sealed class Options
    {
        public string Home, Python, ModulePath, Level;
        public bool Portable;
        public readonly bool IgnoreQuiet = Environment.GetEnvironmentVariable("CHASER_OVERLAY_IGNORE_QUIET") == "1";  // for testing the strip on a computer in do not disturb

        public static Options Read(string[] args)
        {
            var found = new Options();
            string here = AppDomain.CurrentDomain.BaseDirectory;
            for (int i = 0; i + 1 < args.Length; i += 2)
            {
                if (args[i] == "--home") found.Home = args[i + 1];
                else if (args[i] == "--python") found.Python = args[i + 1];
                else if (args[i] == "--path") found.ModulePath = args[i + 1];
                else if (args[i] == "--level") found.Level = args[i + 1];
            }
            string bundled = Path.Combine(here, "python", "python.exe");
            if (found.Python == null && File.Exists(bundled))
            {
                found.Portable = true;
                found.Python = bundled;
                found.ModulePath = Path.Combine(here, "app", "src");
                string own = Path.Combine(here, "portable.json");
                if (found.Home == null && File.Exists(own))
                {
                    var value = Json.Object(File.ReadAllText(own, Encoding.UTF8));
                    string home = Json.Text(value, "home");
                    if (home.Length > 0) found.Home = Environment.ExpandEnvironmentVariables(home);
                }
            }
            if (found.Home == null) found.Home = Environment.GetEnvironmentVariable("CHASER_AGENT_HOME");
            if (string.IsNullOrEmpty(found.Home))
                found.Home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "ChaserAgent");
            found.Home = Path.GetFullPath(found.Home).TrimEnd('\\', '/');
            return found;
        }

        /// <summary>One overlay per settings folder. The command line works this name out the same way.</summary>
        public string Channel()
        {
            using (var sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(Encoding.UTF8.GetBytes(Home.ToLowerInvariant()));
                var text = new StringBuilder("chaser-overlay-");
                for (int i = 0; i < 8; i++) text.Append(hash[i].ToString("x2"));
                return text.ToString();
            }
        }
    }

    static class Json
    {
        public static Dictionary<string, object> Object(string text)
        {
            try { return new JavaScriptSerializer { MaxJsonLength = 4000000 }.Deserialize<Dictionary<string, object>>(text) ?? new Dictionary<string, object>(); }
            catch (ArgumentException) { return new Dictionary<string, object>(); }
            catch (InvalidOperationException) { return new Dictionary<string, object>(); }
        }

        public static string Write(object value) { return new JavaScriptSerializer { MaxJsonLength = 4000000 }.Serialize(value); }

        public static string Text(Dictionary<string, object> value, string name)
        {
            object found;
            return value.TryGetValue(name, out found) && found is string ? (string)found : "";
        }

        public static int Number(Dictionary<string, object> value, string name, int fallback)
        {
            object found;
            if (!value.TryGetValue(name, out found) || found == null) return fallback;
            try { return Convert.ToInt32(found); } catch (Exception) { return fallback; }
        }

        public static bool Flag(Dictionary<string, object> value, string name, bool fallback)
        {
            object found;
            return value.TryGetValue(name, out found) && found is bool ? (bool)found : fallback;
        }

        public static List<string> Texts(Dictionary<string, object> value, string name)
        {
            var rows = new List<string>();
            object found;
            if (value.TryGetValue(name, out found) && found is System.Collections.IEnumerable && !(found is string))
                foreach (object row in (System.Collections.IEnumerable)found) if (row is string) rows.Add((string)row);
            return rows;
        }

        public static List<Dictionary<string, object>> Rows(Dictionary<string, object> value, string name)
        {
            var rows = new List<Dictionary<string, object>>();
            object found;
            if (value.TryGetValue(name, out found) && found is System.Collections.IEnumerable && !(found is string))
                foreach (object row in (System.Collections.IEnumerable)found) if (row is Dictionary<string, object>) rows.Add((Dictionary<string, object>)row);
            return rows;
        }
    }

    /// <summary>Where the overlay was left: level, corner, screen, and whether it hides from capture.</summary>
    sealed class Place
    {
        public string Level = "bar", Small = "icon", Corner = "tr", Screen = "";
        public int Dx = 16, Dy = 16;
        public bool Exclude = true;
        /// <summary>What it may come up for. The count by the clock shows either way.</summary>
        public bool Needs = true, Ends = true, Reminders = true;
        readonly string file;

        public Place(string home) { file = Path.Combine(home, "overlay.json"); }

        /// <summary>Nobody has placed it yet: this is the first time it opens.</summary>
        public bool New { get { return !File.Exists(file); } }

        public void Load()
        {
            if (!File.Exists(file)) return;
            try
            {
                var value = Json.Object(File.ReadAllText(file, Encoding.UTF8));
                if (Array.IndexOf(Window.Levels, Json.Text(value, "level")) >= 0) Level = Json.Text(value, "level");
                if (Window.IsSmall(Json.Text(value, "small"))) Small = Json.Text(value, "small");
                if (Array.IndexOf(new[] { "tr", "tl", "br", "bl" }, Json.Text(value, "corner")) >= 0) Corner = Json.Text(value, "corner");
                Screen = Json.Text(value, "screen");
                Dx = Math.Max(0, Json.Number(value, "dx", 16));
                Dy = Math.Max(0, Json.Number(value, "dy", 16));
                Exclude = Json.Flag(value, "exclude", true);
                Needs = Json.Flag(value, "pop_needs", true);
                Ends = Json.Flag(value, "pop_ends", true);
                Reminders = Json.Flag(value, "pop_reminders", true);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        public void Save()
        {
            try
            {
                string temporary = file + ".new";
                File.WriteAllText(temporary, Json.Write(new Dictionary<string, object> {
                    { "level", Level }, { "small", Small }, { "corner", Corner }, { "screen", Screen }, { "dx", Dx }, { "dy", Dy }, { "exclude", Exclude },
                    { "pop_needs", Needs }, { "pop_ends", Ends }, { "pop_reminders", Reminders } }), new UTF8Encoding(false));
                if (File.Exists(file)) File.Replace(temporary, file, null); else File.Move(temporary, file);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    /// <summary>The local service: its port and token come from the Python side over a private pipe, never a command line.</summary>
    sealed class Service
    {
        readonly Options options;
        string token = "";
        public int Port;
        public string Message = "Starting Chaser…";
        public Dictionary<string, object> Shortcuts = new Dictionary<string, object>();

        public Service(Options options) { this.options = options; }

        public bool Known { get { return token.Length == 64 && Port > 0; } }
        public string Origin { get { return "http://127.0.0.1:" + Port; } }
        public string Page { get { return Origin + "/?overlay=1#token=" + token; } }

        /// <summary>Ask the Python side where the service is. It starts one only when told it may. Told it may revive, it brings back one
        /// that's off when nobody stopped it, and leaves alone one that you did.</summary>
        public bool Connect(bool mayStart, bool mayRevive = false)
        {
            if (string.IsNullOrEmpty(options.Python) || !File.Exists(options.Python))
            {
                Message = "Start the overlay with: chaser overlay";
                return false;
            }
            var start = new ProcessStartInfo(options.Python, "-X utf8 -m chaser_agent.overlay connect" + (mayStart ? "" : mayRevive ? " --revive" : " --no-start"))
            {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8,
                WorkingDirectory = Directory.Exists(options.Home) ? options.Home : AppDomain.CurrentDomain.BaseDirectory
            };
            start.EnvironmentVariables["CHASER_AGENT_HOME"] = options.Home;
            start.EnvironmentVariables["PYTHONUTF8"] = "1";
            if (!string.IsNullOrEmpty(options.ModulePath)) start.EnvironmentVariables["PYTHONPATH"] = options.ModulePath;
            try
            {
                using (var process = Process.Start(start))
                {
                    string line = process.StandardOutput.ReadToEnd();
                    process.WaitForExit(5000);
                    int at = line.LastIndexOf("{\"chaser_overlay\"", StringComparison.Ordinal);
                    var value = Json.Object(at >= 0 ? line.Substring(at) : "{}");
                    if (!Json.Flag(value, "ok", false))
                    {
                        Message = Json.Text(value, "message").Length > 0 ? Json.Text(value, "message") : "Chaser isn't running.";
                        return false;
                    }
                    token = Json.Text(value, "token");
                    Port = Json.Number(value, "port", 0);
                    object chords;
                    if (value.TryGetValue("shortcuts", out chords) && chords is Dictionary<string, object>) Shortcuts = (Dictionary<string, object>)chords;
                    Message = "";
                    return Known;
                }
            }
            catch (System.ComponentModel.Win32Exception) { Message = "Chaser's Python could not be started."; return false; }
        }

        public string Call(string method, string path, string body) { return Call(method, path, body, 8000); }

        public string Call(string method, string path, string body, int milliseconds)
        {
            var request = (HttpWebRequest)WebRequest.Create(Origin + path);
            request.Method = method;
            request.Proxy = null;
            request.Timeout = milliseconds;
            request.AllowAutoRedirect = false;
            request.Headers["Authorization"] = "Bearer " + token;
            if (body != null)
            {
                byte[] data = Encoding.UTF8.GetBytes(body);
                request.ContentType = "application/json";
                request.ContentLength = data.Length;
                using (var stream = request.GetRequestStream()) stream.Write(data, 0, data.Length);
            }
            using (var reply = request.GetResponse())
            using (var reader = new StreamReader(reply.GetResponseStream(), Encoding.UTF8)) return reader.ReadToEnd();
        }

        /// <summary>The Stop key: cancel everything running or waiting. Works even if the page has hung.</summary>
        public int StopEverything()
        {
            var status = Json.Object(Call("GET", "/v1/agent/status", null));
            var ids = Json.Texts(status, "active_sessions");
            ids.AddRange(Json.Texts(status, "waiting_for_operator"));
            int stopped = 0;
            foreach (string id in ids)
            {
                try { Call("POST", "/v1/agent/sessions/" + id + "/cancel", "{}"); stopped++; } catch (WebException) { }
            }
            return stopped;
        }
    }

    sealed class HotKey { public int Id; public string Name, Chord; public bool Held; }

    sealed partial class Window : Form
    {
        // Four of them are small: nothing at all but the icon by the clock, just a face, a head in a box, and a tab on the side of the screen.
        // Two more only ever come for a moment, so they can't be chosen: the strip (ChaserRest.cs), and "ask", which is where you say what
        // you want done with what you dropped Chaser on (ChaserPoint.cs).
        public static readonly string[] Levels = { "rest", "mini", "icon", "side", "bar", "panel", "full" };
        public static bool IsSmall(string which) { return which == "mini" || which == "icon" || which == "side" || which == "rest"; }
        const int HotSummon = 1, HotTalk = 4, HotCancel = 9;
        const string OwnLink = "https://chaser.invalid/";  // links on our own notes; they never leave this program: see NavigationStarting
        static readonly Color Ink = Color.FromArgb(18, 59, 49);

        readonly Options options;
        readonly Place place;
        readonly Service service;
        readonly WebView2 view = new WebView2();
        readonly NotifyIcon tray = new NotifyIcon();
        readonly List<HotKey> keys = new List<HotKey>();
        readonly System.Windows.Forms.Timer drag = new System.Windows.Forms.Timer { Interval = 12 };
        readonly System.Windows.Forms.Timer held = new System.Windows.Forms.Timer { Interval = 25 };
        readonly System.Windows.Forms.Timer watch = new System.Windows.Forms.Timer { Interval = 1500 };
        readonly Native.WinEvent onForeground;
        readonly Icon baseIcon;
        IntPtr hook, before;
        string level = "bar", beforeSummon = "bar", yieldedFrom, peekedFrom, tone = "idle", badge = "", reason = "", noted = "";
        bool viewing, pageReady, contact, connecting, startNext, quitting, hiddenByPerson, hiddenForPresentation, shown, told;
        int waiting = -1, misses, talkKey;
        uint talkMods;
        bool escHeld, listening;
        LiveWords ears;
        volatile uint holdMods;  // the talk keys, when they're only Ctrl, Alt, Shift and the Windows key
        volatile bool watchingKeys;  // the page is showing the keys, so it wants to light them
        HashSet<string> needing = new HashSet<string>(), ended = new HashSet<string>(), broken = new HashSet<string>();
        Point grab, dragStart;
        bool Held { get { return drag.Enabled || (settling && pointing); } }  // in your hand, or just let go and still finding out on what
        bool pointing;  // this drag is of a small Chaser, far enough to mean it, so it may choose what's under it
        DateTime nextTry = DateTime.MinValue;
        ToolStripMenuItem excludeItem, waitingItem, startItem;

        public Window(Options options)
        {
            this.options = options;
            Directory.CreateDirectory(options.Home);
            place = new Place(options.Home);
            if (options.Portable && place.New) place.Level = "panel";  // the first thing a new person sees is the welcome, not a bar
            place.Load();
            service = new Service(options);
            level = options.Level != null && Array.IndexOf(Levels, options.Level) >= 0 ? options.Level : place.Level;
            Text = "Chaser";
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = false;
            BackColor = Ink;
            AutoScaleMode = AutoScaleMode.None;
            baseIcon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            Icon = baseIcon;
            view.Dock = DockStyle.Fill;
            view.DefaultBackgroundColor = Ink;
            Controls.Add(cover);  // first, so it's over the page
            Controls.Add(view);
            uncover.Tick += delegate { Uncover(); };  // a page that never answers doesn't leave it covered
            drag.Tick += OnDrag;
            strip.Tick += delegate { StripTick(); };
            watch.Tick += delegate { Watch(); };
            held.Tick += delegate { if ((Native.GetAsyncKeyState(talkKey) & 0x8000) == 0) { held.Stop(); Talk("up"); } };
            onForeground = delegate { if (IsHandleCreated && !quitting) BeginInvoke((Action)Watch); };
            BuildTray();
            ears = new LiveWords(delegate(string sure, string maybe) { Post(delegate { Send(new Dictionary<string, object> { { "type", "words" }, { "sure", sure }, { "maybe", maybe } }); }); });
            // It does next to nothing, and has to be on time: on a busy computer a late look makes a tap read as a hold.
            new Thread(LookAtKeys) { IsBackground = true, Name = "talk keys", Priority = ThreadPriority.Highest }.Start();
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams made = base.CreateParams;
                made.ExStyle |= (int)Native.WS_EX_TOOLWINDOW | 0x8;  // topmost, and out of Alt+Tab until it's full size
                return made;
            }
        }

        // --- Starting ------------------------------------------------------------------------------

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            ApplyExclusion();
            Arrange();
            hook = Native.SetWinEventHook(3, 3, IntPtr.Zero, onForeground, 0, 0, 0);  // the window in front changed
        }

        protected override async void OnShown(EventArgs e)
        {
            base.OnShown(e);
            shown = true;
            Arrange();
            watch.Start();
            try
            {
                string data = Path.Combine(options.Home, "overlay-webview");
                var environment = await CoreWebView2Environment.CreateAsync(null, data, new CoreWebView2EnvironmentOptions("--autoplay-policy=no-user-gesture-required"));  // so it can answer aloud
                var controller = environment.CreateCoreWebView2ControllerOptions();
                controller.IsInPrivateModeEnabled = true;  // nothing about the work is written to a browser profile
                await view.EnsureCoreWebView2Async(environment, controller);
            }
            catch (Exception error)
            {
                Tell("The overlay needs Microsoft Edge WebView2", error is WebView2RuntimeNotFoundException ? "Install the WebView2 Runtime, then start Chaser again." : error.Message);
                Quit();
                return;
            }
            var core = view.CoreWebView2;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.IsZoomControlEnabled = false;
            core.Settings.IsPasswordAutosaveEnabled = false;
            core.Settings.IsGeneralAutofillEnabled = false;
            core.WebMessageReceived += OnPage;
            core.NavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs args)
            {
                if (args.Uri.StartsWith(OwnLink, StringComparison.Ordinal)) { args.Cancel = true; string act = args.Uri.Substring(OwnLink.Length); BeginInvoke((Action)delegate { OnNote(act); }); }
                else if (!OwnPage(args.Uri) && !args.Uri.StartsWith("data:text/html", StringComparison.Ordinal)) args.Cancel = true;
            };
            core.Settings.IsBuiltInErrorPageEnabled = false;
            core.NavigationCompleted += delegate(object sender, CoreWebView2NavigationCompletedEventArgs args)
            {
                // The service went away between answering and serving the page. Say so on a page of ours, which can be moved, hidden and closed.
                if (args.IsSuccess || quitting || args.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled) return;
                BeginInvoke((Action)delegate { contact = pageReady = false; noted = ""; Note("Chaser stopped answering.", true); Paint("blocked"); });
            };
            core.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs args) { args.Handled = true; OpenOutside(args.Uri); };
            core.PermissionRequested += delegate(object sender, CoreWebView2PermissionRequestedEventArgs args)
            {
                // The microphone, for our own page only. The page opens it while you hold the talk keys and shuts it when you let go.
                args.State = args.PermissionKind == CoreWebView2PermissionKind.Microphone && OwnPage(args.Uri) ? CoreWebView2PermissionState.Allow : CoreWebView2PermissionState.Deny;
                args.Handled = true;
            };
            core.ProcessFailed += delegate { pageReady = false; if (service.Known && !quitting) BeginInvoke((Action)delegate { core.Navigate(service.Page); }); };
            Reach(true);
        }

        bool OwnPage(string uri)
        {
            Uri parsed;
            return service.Known && Uri.TryCreate(uri, UriKind.Absolute, out parsed) && parsed.Scheme == "http" && parsed.Host == "127.0.0.1" && parsed.Port == service.Port;
        }

        static void OpenOutside(string uri)
        {
            Uri parsed;
            if (!Uri.TryCreate(uri, UriKind.Absolute, out parsed)) return;
            if (parsed.Scheme != "https" && !(parsed.Scheme == "http" && parsed.Host == "127.0.0.1")) return;
            try { Process.Start(new ProcessStartInfo(parsed.AbsoluteUri) { UseShellExecute = true }); } catch (System.ComponentModel.Win32Exception) { }
        }

        /// <summary>Find the service, off the window's thread. A person's action, or opening Chaser, may start one. A quiet check may only bring
        /// back one that went off by itself.</summary>
        void Reach(bool mayStart)
        {
            if (quitting || view.CoreWebView2 == null) return;  // the page isn't ready yet: opening Chaser asks again when it is
            if (mayStart && !pageReady) Note("Starting Chaser. On a busy computer this can take a minute or two.", false);
            if (connecting) { startNext |= mayStart; return; }  // Start pressed during a quiet check waits for it, and isn't lost
            connecting = true;
            Task.Factory.StartNew(delegate
            {
                bool ok = service.Connect(mayStart, true);
                Later(delegate
                {
                    connecting = false;
                    if (StartWaiting(ok)) return;
                    contact = ok;
                    misses = 0;
                    if (ok || mayStart) reason = ok ? "" : service.Message;
                    if (ok)
                    {
                        HoldKeys();
                        pageReady = false;
                        noted = "";
                        view.CoreWebView2.Navigate(service.Page);
                        Poll();
                    }
                    else { nextTry = DateTime.UtcNow.AddSeconds(20); Note(reason.Length > 0 ? reason : service.Message, true); Paint("blocked"); if (level == "rest") Conceal(false); }  // a quiet retry never replaces why it failed
                });
            });
        }

        /// <summary>Do the start that was asked for while a check was running, unless the check found Chaser already up.</summary>
        bool StartWaiting(bool found)
        {
            bool start = startNext && !found;
            startNext = false;
            if (start) Reach(true);
            return start;
        }

        /// <summary>A shortcut was changed in Settings: read the choices again and hold the new keys.</summary>
        void RereadKeys()
        {
            if (connecting || quitting) return;
            connecting = true;
            Task.Factory.StartNew(delegate
            {
                bool ok = service.Connect(false);
                Later(delegate
                {
                    connecting = false;
                    if (ok) HoldKeys();
                    StartWaiting(ok);
                    Send(new Dictionary<string, object> { { "type", "keys" }, { "keys", KeyRows() } });
                });
            });
        }

        void Later(Action action) { if (IsHandleCreated && !IsDisposed && !quitting) try { BeginInvoke(action); } catch (InvalidOperationException) { } }

        /// <summary>A page of our own for when there's no service to serve one. Like every other state, it can be moved, hidden and closed.</summary>
        void Note(string text, bool offerStart)
        {
            if (view.CoreWebView2 == null || pageReady || noted == text) return;
            noted = text;
            view.CoreWebView2.NavigateToString("<!doctype html><meta charset=utf-8><style>html{color-scheme:dark}body{margin:0;height:100vh;display:flex;align-items:center;gap:10px;box-sizing:border-box;padding:0 10px 0 16px;" +
                "background:#123b31;color:#f8f2e2;font:13px/1.4 'Segoe UI Variable Text','Segoe UI',sans-serif;box-shadow:inset 2px 0 0 #f0b45a;overflow:hidden;cursor:default;user-select:none}p{margin:0;flex:1;max-width:60ch}a{flex:none;color:#c9d6cd;text-decoration:none;" +
                "width:28px;height:28px;display:grid;place-items:center;border-radius:6px;font-size:15px}a:hover,a:focus-visible{background:#1c4d41;color:#fff}a.go{width:auto;padding:0 12px;background:#f0b45a;color:#1b1305;font-weight:600;font-size:13px}" +
                "a.go:hover{background:#ffc876;color:#1b1305}@media(max-width:120px){p,a{display:none}body{justify-content:center;padding:0}body:after{content:'!';font-size:24px;font-weight:700;color:#f0b45a}}</style>" +
                "<body onmousedown=\"if(!event.target.closest('a')&&event.button==0)location.href='" + OwnLink + "drag'\"><p>" + WebUtility.HtmlEncode(text) + "</p>" +
                (offerStart ? "<a class=go href=\"" + OwnLink + "start\">Start Chaser</a>" : "") +
                "<a href=\"" + OwnLink + "hide\" title=Hide aria-label=Hide>&#8211;</a><a href=\"" + OwnLink + "close\" title=\"Close the overlay\" aria-label=\"Close the overlay\">&#10005;</a>");
        }

        void OnNote(string act)
        {
            if (act == "start") { noted = ""; Reach(true); }
            else if (act == "hide") Conceal(true);
            else if (act == "close") Quit();
            else if (act == "drag") StartDrag();
        }

        void StartDrag()
        {
            if (level == "full" || Held) return;
            Native.RECT rect;
            Native.GetWindowRect(Handle, out rect);
            Point cursor = Cursor.Position;
            // Word of the drag can come late, with the pointer already gone ahead. It's still held by the part you'd expect.
            grab = new Point(Math.Max(8, Math.Min(rect.Right - rect.Left - 8, cursor.X - rect.Left)), Math.Max(8, Math.Min(rect.Bottom - rect.Top - 8, cursor.Y - rect.Top)));
            dragStart = cursor;
            pointing = false;
            drag.Start();
        }

        // --- Changing size ---------------------------------------------------------------------------
        // The window changes size at once and the page draws a moment later, longer on a busy computer. Until it has, the old shape would show
        // inside the new window. So a plain cover goes over it, in the same turn, and comes off when the page says that it's drawn.

        readonly CoverPanel cover = new CoverPanel();
        readonly System.Windows.Forms.Timer uncover = new System.Windows.Forms.Timer { Interval = 5000 };
        string drawnFor = "";
        int change;

        sealed class CoverPanel : Control
        {
            public CoverPanel() { SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.Opaque | ControlStyles.ResizeRedraw, true); Visible = false; }
            protected override void OnPaint(PaintEventArgs e)
            {
                if (Width < 1 || Height < 1) return;
                using (var fill = new LinearGradientBrush(ClientRectangle, Color.FromArgb(1, 3, 3), Color.FromArgb(10, 25, 27), 90f)) e.Graphics.FillRectangle(fill, ClientRectangle);
            }
        }

        /// <summary>What the page has to be drawn for. The strip growing by a line is the same shape, so it isn't covered.</summary>
        string Shape { get { return level + (viewing ? " viewing" : "") + (level == "strip" && Slim ? " slim" : ""); } }

        void Cover(int w, int h)
        {
            cover.Bounds = new Rectangle(0, 0, w, h);
            cover.Visible = true;
            cover.BringToFront();
            cover.Refresh();
            uncover.Stop();
            uncover.Start();
        }

        void Uncover() { uncover.Stop(); cover.Visible = false; }

        // --- Size and place --------------------------------------------------------------------------

        Screen TargetScreen()
        {
            foreach (Screen screen in Screen.AllScreens) if (screen.DeviceName == place.Screen) return screen;
            return Screen.PrimaryScreen;
        }

        static double ScaleOf(Screen screen)
        {
            var middle = new Point(screen.Bounds.Left + screen.Bounds.Width / 2, screen.Bounds.Top + screen.Bounds.Height / 2);
            uint x, y;
            return Native.GetDpiForMonitor(Native.MonitorFromPoint(middle, 2), 0, out x, out y) == 0 && x > 0 ? x / 96.0 : 1.0;
        }

        Size SizeOf(string which)
        {
            if (viewing) return new Size(1000, 820);
            if (which == "mini") return new Size(48, 48);  // just the face
            if (which == "icon") return new Size(72, 108);  // the head, and the microphone under it
            if (which == "side") return new Size(46, 150);
            if (which == "strip" && Slim) return new Size(340, 48);  // slides out from the face at the face's own height
            if (which == "strip") return new Size(400, stripHeight);
            if (which == "rest") return new Size(400, 60);
            if (which == "ask") return new Size(440, askHeight);
            return which == "bar" ? new Size(440, 76) : new Size(440, 640);
        }

        /// <summary>Put the window where it belongs. It grows inward from its own corner, so the corner never moves.</summary>
        void Arrange()
        {
            if (!IsHandleCreated) return;
            Screen screen = TargetScreen();
            Rectangle area = screen.WorkingArea;
            bool full = level == "full" && !viewing;
            int x = area.Left, y = area.Top, w = area.Width, h = area.Height;
            if (!full)
            {
                double scale = ScaleOf(screen);
                Size size = SizeOf(level);
                w = Math.Min((int)Math.Round(size.Width * scale), area.Width);
                h = Math.Min((int)Math.Round(size.Height * scale), area.Height);
                int dx = level == "side" && !viewing ? 0 : (int)Math.Round(place.Dx * scale), dy = (int)Math.Round(place.Dy * scale);
                x = place.Corner[1] == 'r' ? area.Right - w - dx : area.Left + dx;
                y = place.Corner[0] == 't' ? area.Top + dy : area.Bottom - h - dy;
                x = Math.Max(area.Left, Math.Min(x, area.Right - w));
                y = Math.Max(area.Top, Math.Min(y, area.Bottom - h));
                if (level == "ask") { Point beside = BesideIt(w, h, (int)(12 * scale), x, y); x = beside.X; y = beside.Y; }
            }
            if (level == "rest") x = y = -32000;  // while it starts up; after that it isn't shown at all
            // Filling the screen it becomes an ordinary window: other apps can cover it, and it has a taskbar button.
            // Small, it stays above everything and keeps out of Alt+Tab.
            long style = Native.GetWindowLongPtr(Handle, Native.GWL_EXSTYLE).ToInt64();
            long wanted = full ? (style & ~Native.WS_EX_TOOLWINDOW) | Native.WS_EX_APPWINDOW : (style & ~Native.WS_EX_APPWINDOW) | Native.WS_EX_TOOLWINDOW;
            // There's nothing to type into at these sizes, so clicking the microphone leaves the keyboard with the app you're in.
            wanted = IsSmall(level) || level == "strip" ? wanted | Native.WS_EX_NOACTIVATE : wanted & ~Native.WS_EX_NOACTIVATE;
            if (((wanted ^ style) & ~Native.WS_EX_NOACTIVATE) == 0) { if (wanted != style) Native.SetWindowLongPtr(Handle, Native.GWL_EXSTYLE, new IntPtr(wanted)); }
            else
            {
                bool visible = Visible && shown;
                if (visible) Native.ShowWindow(Handle, 0);
                Native.SetWindowLongPtr(Handle, Native.GWL_EXSTYLE, new IntPtr(wanted));
                if (visible) Native.ShowWindow(Handle, full ? 5 : 8);
            }
            string shape = Shape;
            bool redraw = shape != drawnFor && pageReady && Visible && level != "rest";
            if (level == "rest" || !Visible) drawnFor = ""; else drawnFor = shape;
            if (redraw) Cover(w, h);
            int corners = full ? 1 : 2;
            Native.DwmSetWindowAttribute(Handle, 33, ref corners, 4);
            Native.SetWindowPos(Handle, full ? Native.NOTOPMOST : Native.TOPMOST, x, y, w, h, Native.SWP_NOACTIVATE);
            if (redraw) Send(new Dictionary<string, object> { { "type", "change" }, { "change", ++change }, { "level", level }, { "wide", full ? 0 : (int)Math.Round(w / ScaleOf(screen)) } });
        }

        void SetLevel(string wanted, bool keep)
        {
            if (wanted == "small") wanted = place.Small;
            if (Array.IndexOf(Levels, wanted) < 0 && (keep || (wanted != "strip" && wanted != "ask"))) return;
            if (keep && aim.Enabled) StopAim(false);  // choosing a size ends choosing with a click
            if (settling && pointing) { EndLook(); pointing = false; PutDown(); }  // so does letting go of it, still finding out on what
            bool rested = level == "rest";
            viewing = false;
            level = wanted;
            if (keep)
            {
                yieldedFrom = peekedFrom = null;
                if (stripFrom != null) DropStrip();
                if (IsSmall(wanted)) place.Small = wanted;
                place.Level = wanted;
                place.Save();
            }
            Arrange();
            if (view.CoreWebView2 != null)
                view.CoreWebView2.MemoryUsageTargetLevel = IsSmall(wanted) ? CoreWebView2MemoryUsageTargetLevel.Low : CoreWebView2MemoryUsageTargetLevel.Normal;
            SendLevel();
            if (wanted == "rest") { if (pageReady) Conceal(false); }
            else if (rested && shown && !hiddenByPerson && !hiddenForPresentation) Show(false);
        }

        void SendLevel() { sentSlim = level == "strip" && Slim; Send(new Dictionary<string, object> { { "type", "level" }, { "level", level }, { "small", place.Small }, { "slim", sentSlim }, { "edge", place.Corner[1] == 'r' ? "right" : "left" } }); }

        /// <summary>Small, there's no room for words. When there are some to read it opens to the bar, then goes back.</summary>
        void Peek(bool on)
        {
            if (on)
            {
                if (!IsSmall(level) && level != "strip") return;
                string was = level;
                SetLevel("bar", false);
                peekedFrom = was;
            }
            else if (peekedFrom != null)
            {
                string back = peekedFrom;
                peekedFrom = null;
                if (level == "bar") SetLevel(back, false);
            }
        }

        void OnDrag(object sender, EventArgs e)
        {
            Point now = Cursor.Position;
            if ((Native.GetAsyncKeyState(1) & 0x8000) != 0)
            {
                double scale = ScaleOf(Screen.FromPoint(now));
                if (!pointing && IsSmall(level) && Math.Abs(now.X - dragStart.X) + Math.Abs(now.Y - dragStart.Y) > 36 * scale) { pointing = true; BeginLook(); Lift(now); }
                if (!pointing) { Native.SetWindowPos(Handle, IntPtr.Zero, now.X - grab.X, now.Y - grab.Y, 0, 0, Native.SWP_NOACTIVATE | Native.SWP_NOSIZE | 4); return; }
                bool moving = OnlyMoving(now);
                Carry(now, moving, Screen.FromPoint(now).Bounds, scale);
                LookUnder(now, moving);
                return;
            }
            drag.Stop();
            if (pointing) Dropped(now, OnlyMoving(now)); else Settle();
        }

        /// <summary>Shift, or close to the edge where it lives, means you're only moving it.</summary>
        static bool OnlyMoving(Point at)
        {
            Screen screen = Screen.FromPoint(at);
            int near = (int)(48 * ScaleOf(screen));
            return Native.Down(0x10) || !Rectangle.Inflate(screen.WorkingArea, -near, -near).Contains(at);
        }

        /// <summary>Let go: remember the nearest corner of whichever screen it's on, and pull in to it when close.</summary>
        void Settle()
        {
            Native.RECT rect;
            Native.GetWindowRect(Handle, out rect);
            // Carried, it's beside the pointer and pointer sized, so where you let go is where the pointer is.
            Point held = pointing ? letGoAt : new Point((rect.Left + rect.Right) / 2, (rect.Top + rect.Bottom) / 2);
            Screen screen = Screen.FromPoint(held);
            Rectangle area = screen.WorkingArea;
            double scale = ScaleOf(screen);
            bool right = held.X * 2 > area.Left + area.Right, bottom = held.Y * 2 > area.Top + area.Bottom, byEdge = false;
            if (pointing)
            {
                Size size = SizeOf(level == "side" ? "icon" : level);
                int w = (int)(size.Width * scale), h = (int)(size.Height * scale);
                byEdge = Math.Min(held.X - area.Left, area.Right - held.X) <= 14 * scale;
                rect.Left = Math.Max(area.Left, Math.Min(held.X - w / 2, area.Right - w)); rect.Right = rect.Left + w;
                rect.Top = Math.Max(area.Top, Math.Min(held.Y - h / 2, area.Bottom - h)); rect.Bottom = rect.Top + h;
                pointing = false;
            }
            int dx = (int)Math.Round((right ? area.Right - rect.Right : rect.Left - area.Left) / scale);
            int dy = (int)Math.Round((bottom ? area.Bottom - rect.Bottom : rect.Top - area.Top) / scale);
            place.Screen = screen.DeviceName;
            place.Corner = (bottom ? "b" : "t") + (right ? "r" : "l");
            place.Dy = dy < 48 ? 16 : dy;
            // Small and let go against the side of the screen, it becomes a tab there. Pulled away, it's a box again.
            bool docked = IsSmall(level) && level != "mini" && (byEdge || dx <= 6);
            if (!docked) place.Dx = dx < 48 ? 16 : dx;
            place.Save();
            if (IsSmall(level)) SetLevel(docked ? "side" : level == "mini" ? "mini" : "icon", yieldedFrom == null); else Arrange();
        }

        // --- Showing, hiding and stepping aside --------------------------------------------------------

        void Reveal(bool activate)
        {
            hiddenByPerson = hiddenForPresentation = false;
            if (activate && stripFrom != null) DropStrip();
            if (level == "rest" || (activate && level == "strip")) SetLevel(activate ? "panel" : "bar", false);
            Show(activate);
        }

        async void Conceal(bool byPerson)
        {
            if (byPerson) { hiddenByPerson = level != "rest"; if (stripFrom != null) DropStrip(); }
            if (!Visible) return;
            if (settling && pointing) LeaveOff();
            Visible = false;
            view.Visible = false;
            if (byPerson && !told) { told = true; Tell("Chaser is still here", "Find it by the clock, or press " + ChordOf("summon") + "."); }
            // A hidden page needs no processor time. The tray keeps watching for anything that needs an answer.
            if (view.CoreWebView2 != null) try { await view.CoreWebView2.TrySuspendAsync(); } catch (Exception) { }
        }

        /// <summary>The summon keys: bring Chaser to the screen in use, ready to type. Again puts everything back.</summary>
        void Summon()
        {
            if (aim.Enabled) { StopAim(true); return; }
            IntPtr front = Native.GetForegroundWindow();
            if (front == Handle && Visible)
            {
                SetLevel(beforeSummon, true);
                if (before != IntPtr.Zero) Native.SetForegroundWindow(before);
                return;
            }
            before = front;
            beforeSummon = StandsAt();
            if (stripFrom != null) DropStrip();
            if (front != IntPtr.Zero && level != "full") { place.Screen = Screen.FromHandle(front).DeviceName; place.Save(); }
            if (IsSmall(level) || level == "bar" || level == "strip") SetLevel("panel", false);
            Reveal(true);
            Send(FrontWindow(front));
            Send(new Dictionary<string, object> { { "type", "focus" } });
        }

        /// <summary>The talk keys went down or up. Chaser shows that it's listening at whatever size it is; the window you're in keeps the keyboard.</summary>
        readonly Stopwatch clock = Stopwatch.StartNew();

        void Post(Action work) { if (IsHandleCreated && !quitting) try { BeginInvoke(work); } catch (InvalidOperationException) { } }

        /// <summary>
        /// Which of the talk keys are down, forty times a second. While they are, it also checks whether any other key joined them,
        /// without keeping which. Only when one stays down with them, so talking can't start, is it named to you. While the page is showing the shortcuts, it's told which of those keys are down so it can light them.
        /// </summary>
        void LookAtKeys()
        {
            var keysNow = new HeldKeys();
            string lit = "";
            bool masked = false;
            long inTheWay = 0;  // since when another key has been down with the talk keys. -1 once you've been told
            while (!quitting)
            {
                Thread.Sleep(25);
                uint want = holdMods, down = 0;
                if (Native.Down(0x12)) down |= 1;
                if (Native.Down(0x11)) down |= 2;
                if (Native.Down(0x10)) down |= 4;
                if (Native.Down(0x5B) || Native.Down(0x5C)) down |= 8;
                bool all = want != 0 && (down & want) == want, any = (down & want) != 0;
                // Let go of by itself, the Windows key opens Start. A key that does nothing, pressed with it, tells Windows it was part of a shortcut.
                if ((down & 8) == 0) masked = false;
                else if (!masked && (all || (watchingKeys && down != 8))) { masked = true; Native.keybd_event(0xE8, 0, 0, UIntPtr.Zero); Native.keybd_event(0xE8, 0, 2, UIntPtr.Zero); }
                bool other = false;
                int extra = 0;
                if (any && down != 0)
                {
                    other = (down & ~want) != 0;
                    if (all) for (int key = 8; key < 0xE0 && !other; key++) if ((key < 0x10 || key > 0x12) && key != 0x5B && key != 0x5C && (key < 0xA0 || key > 0xA5) && Native.Down(key)) { other = true; extra = key; }
                }
                // A key that's stuck, or that another program keeps down, would make the talk keys look dead. Held this long with one, you meant to talk.
                if (!all || !other) inTheWay = 0;
                else if (inTheWay == 0) inTheWay = clock.ElapsedMilliseconds;
                else if (inTheWay > 0 && clock.ElapsedMilliseconds - inTheWay > 900)
                {
                    inTheWay = -1;
                    uint more = down & ~want;
                    string name = extra != 0 ? KeyName(extra) : (more & 2) != 0 ? "Ctrl" : (more & 1) != 0 ? "Alt" : (more & 4) != 0 ? "Shift" : "Windows";
                    Post(delegate { Send(new Dictionary<string, object> { { "type", "inTheWay" }, { "key", name } }); });
                }
                foreach (KeyValuePair<string, long> told in keysNow.Look(all, any, other, clock.ElapsedMilliseconds)) { string what = told.Key; long at = told.Value; Post(delegate { Talk(what, at); }); }
                if (!watchingKeys) { lit = ""; continue; }
                var names = new List<string>();
                if ((down & 2) != 0) names.Add("ctrl");
                if ((down & 1) != 0) names.Add("alt");
                if ((down & 4) != 0) names.Add("shift");
                if ((down & 8) != 0) names.Add("win");
                foreach (KeyValuePair<string, int> own in ownKeys) if (Native.Down(own.Value)) names.Add(own.Key);
                string now = string.Join("+", names);
                if (now == lit) continue;
                lit = now;
                Post(delegate { Send(new Dictionary<string, object> { { "type", "pressed" }, { "keys", names } }); });
            }
        }

        /// <summary>What a key says on it. Used only to name one that's down along with the talk keys; it's shown, and never kept.</summary>
        static string KeyName(int key)
        {
            string name = ((Keys)key).ToString();
            if (name.Length == 2 && name[0] == 'D' && char.IsDigit(name[1])) return name.Substring(1);
            if (name.StartsWith("Oem", StringComparison.Ordinal)) return "a punctuation key";
            return name == "Capital" ? "Caps Lock" : name == "Back" ? "Backspace" : name == "Return" ? "Enter" : name == "Next" ? "Page Down" : name == "Prior" ? "Page Up" : name;
        }

        void Talk(string what) { Talk(what, clock.ElapsedMilliseconds); }

        /// <summary>
        /// How long the microphone took, from the keys going down to the first sound arriving. Only the time and the number are kept, in
        /// microphone-times.txt beside the settings, and only the last hundred.
        /// </summary>
        void HeardAfter(Dictionary<string, object> message)
        {
            int down = Json.Number(message, "down", -1);  // when the keys went down, by this window's clock. Pressed on the page instead, it says how long
            long took = down >= 0 ? clock.ElapsedMilliseconds - down : Json.Number(message, "ms", -1);
            if (took < 0 || took > 120000) return;
            string file = Path.Combine(options.Home, "microphone-times.txt");
            try
            {
                var kept = new List<string>(File.Exists(file) ? File.ReadAllLines(file) : new string[0]);
                kept.Add(DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss", System.Globalization.CultureInfo.InvariantCulture) + " " + took);
                if (kept.Count > 100) kept.RemoveRange(0, kept.Count - 100);
                File.WriteAllLines(file, kept.ToArray());
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        void Talk(string what, long at)
        {
            if (what == "near" || what == "far") { if (pageReady && Visible) Send(new Dictionary<string, object> { { "type", "talk" }, { "what", what }, { "at", at } }); return; }
            if (what == "down")
            {
                if (!contact) { Peek(true); Reveal(false); return; }
                if (!Visible) StripUp(4000);
                IntPtr front = Native.GetForegroundWindow();
                if (front != Handle) Send(FrontWindow(front));
                if (holdMods == 0) held.Start();
            }
            Send(new Dictionary<string, object> { { "type", "talk" }, { "what", what }, { "at", at } });  // the page may be busy, so it goes by when you pressed
        }

        /// <summary>Esc cancels while you're talking, in whatever app you're in. The rest of the time it's nobody's but that app's.</summary>
        void HoldEscape(bool on)
        {
            if (on == escHeld) return;
            // Twice: by itself, and with the talk keys' own Ctrl, Alt and Shift, which are down while you hold them.
            if (on) { Native.RegisterHotKey(Handle, HotCancel, 0x4000, 0x1B); Native.RegisterHotKey(Handle, HotCancel + 1, talkMods, 0x1B); }
            else { Native.UnregisterHotKey(Handle, HotCancel); Native.UnregisterHotKey(Handle, HotCancel + 1); }
            escHeld = on;
        }

        /// <summary>The app and title of the window you were in. The page offers it; it's only sent if you say so.</summary>
        static Dictionary<string, object> FrontWindow(IntPtr window)
        {
            string app = "", title = "";
            if (window != IntPtr.Zero)
            {
                var text = new StringBuilder(300);
                Native.GetWindowText(window, text, text.Capacity);
                foreach (char c in text.ToString()) title += char.IsControl(c) || char.GetUnicodeCategory(c) == System.Globalization.UnicodeCategory.Format ? ' ' : c;
                title = title.Trim();
                if (title.Length > 160) title = title.Substring(0, 160) + "…";
                uint pid;
                Native.GetWindowThreadProcessId(window, out pid);
                try { using (var process = Process.GetProcessById((int)pid)) app = process.ProcessName; } catch (ArgumentException) { } catch (InvalidOperationException) { }
            }
            return new Dictionary<string, object> { { "type", "front" }, { "app", app }, { "title", title } };
        }

        bool FullScreenHere()
        {
            IntPtr front = Native.GetForegroundWindow();
            if (front == IntPtr.Zero || front == Handle) return false;
            var name = new StringBuilder(64);
            Native.GetClassName(front, name, name.Capacity);
            string kind = name.ToString();
            if (kind == "Progman" || kind == "WorkerW" || kind == "Shell_TrayWnd" || kind == "XamlExplorerHostIslandWindow") return false;
            Native.RECT rect;
            if (!Native.GetWindowRect(front, out rect)) return false;
            Rectangle bounds = TargetScreen().Bounds;
            bool covers = rect.Left <= bounds.Left && rect.Top <= bounds.Top && rect.Right >= bounds.Right && rect.Bottom >= bounds.Bottom;
            return covers && (Native.GetWindowLongPtr(front, Native.GWL_STYLE).ToInt64() & Native.WS_CAPTION) != Native.WS_CAPTION;
        }

        /// <summary>Every second and a half, and whenever the window in front changes.</summary>
        bool keptStill;

        void Watch()
        {
            if (quitting || Held || aim.Enabled) return;
            Settled();
            int state;
            bool presenting = Native.SHQueryUserNotificationState(out state) == 0 && state == 4;
            if (presenting && Visible && Native.GetForegroundWindow() != Handle) { hiddenForPresentation = true; Conceal(false); }
            else if (!presenting && hiddenForPresentation && !hiddenByPerson) Reveal(false);

            bool full = FullScreenHere();
            if (full && yieldedFrom == null && (level == "bar" || level == "panel") && peekedFrom == null && !viewing) { string was = level; SetLevel(place.Small, false); yieldedFrom = was; }
            else if (!full && yieldedFrom != null) { string back = yieldedFrom; yieldedFrom = null; SetLevel(back, false); }

            // Nobody's there to see it, or something full screen is being watched: Chaser keeps still.
            bool still = full || Native.IdleFor() > 120000;
            if (still != keptStill && pageReady) { keptStill = still; Send(new Dictionary<string, object> { { "type", "resting" }, { "on", still } }); }

            // Another always-on-top window may have covered it. This raises it without taking the keyboard.
            if (Visible && level != "full") Native.SetWindowPos(Handle, Native.TOPMOST, 0, 0, 0, 0, Native.SWP_NOACTIVATE | Native.SWP_NOMOVE | Native.SWP_NOSIZE);
            if (contact) { Poll(); PollNotices(); } else if (!connecting && DateTime.UtcNow >= nextTry) { nextTry = DateTime.UtcNow.AddSeconds(30); Reach(false); }
        }

        // --- What needs you -----------------------------------------------------------------------------

        bool polling;
        DateTime lastPoll = DateTime.MinValue;

        void Poll()
        {
            if (polling || (DateTime.UtcNow - lastPoll).TotalSeconds < 2.5) return;
            polling = true;
            lastPoll = DateTime.UtcNow;
            Task.Factory.StartNew(delegate
            {
                string text = null;
                bool old = false;
                try { text = service.Call("GET", "/v1/agent/attention", null); }
                catch (WebException error)
                {
                    var reply = error.Response as HttpWebResponse;
                    old = reply != null && reply.StatusCode == HttpStatusCode.NotFound;
                }
                catch (IOException) { }
                Later(delegate { polling = false; Heard(text, old); });
            });
        }

        void Heard(string text, bool old)
        {
            if (old) { Note("This Chaser service is older than the overlay. Update it, then open the overlay again.", false); Paint("blocked"); return; }
            if (text == null)
            {
                if (++misses < 4) return;
                contact = false;
                reason = "Chaser stopped answering.";
                nextTry = DateTime.UtcNow.AddSeconds(10);
                Send(new Dictionary<string, object> { { "type", "contact" }, { "ok", false } });
                Paint("blocked");
                return;
            }
            misses = 0;
            var value = Json.Object(text);
            Post("{\"type\":\"attention\",\"data\":" + text + "}");
            int count = Json.Number(value, "waiting", 0);
            News(value);
            waiting = count;
            badge = count > 0 ? (count > 9 ? "9+" : count.ToString()) : "";
            someoneConnected = false;
            foreach (var row in Json.Rows(value, "connections")) if (Json.Text(row, "state") == "connected") someoneConnected = true;
            Paint(count > 0 ? "human" : Json.Number(value, "failed", 0) > 0 ? "failed" : Json.Number(value, "working", 0) > 0 ? "live" : Json.Number(value, "silent", 0) > 0 ? "silent" : "idle");
        }

        static string Who(Dictionary<string, object> value, string source)
        {
            object labels, label;
            return value.TryGetValue("labels", out labels) && labels is Dictionary<string, object> && ((Dictionary<string, object>)labels).TryGetValue(source, out label) && label is string ? (string)label : source;
        }

        /// <summary>Something new needs you, or failed, or a task of yours ended. Small, resting or hidden, the strip says so. Open, it's one quiet notice.</summary>
        void News(Dictionary<string, object> value)
        {
            var needs = new HashSet<string>();
            var ends = new HashSet<string>();
            var fails = new HashSet<string>();
            var words = new List<Word>();
            Dictionary<string, object> need = null, end = null;
            int fresh = 0;
            foreach (var row in Json.Rows(value, "items"))
            {
                string state = Json.Text(row, "state"), session = Json.Text(row, "session"), key = Json.Text(row, "key") + "|" + Json.Text(row, "title") + "|" + Json.Text(row, "detail");
                string who = Who(value, Json.Text(row, "source")), line = session.Length > 0 && Json.Text(row, "detail").Length > 0 ? Json.Text(row, "detail") : Json.Text(row, "title");
                if (state == "needs")
                {
                    needs.Add(key);
                    if (needing.Contains(key)) continue;
                    fresh++;
                    need = need ?? row;
                    words.Add(new Word { State = "needs", Who = who, Words = "Needs you", Line = line, Session = session, Key = key });
                }
                else if (state == "failed")
                {
                    fails.Add(key);
                    if (!broken.Contains(key)) words.Add(new Word { State = "failed", Who = who, Words = "Failed", Line = line, Session = session, Key = key });
                }
            }
            foreach (var row in Json.Rows(value, "just_ended"))
            {
                string key = Json.Text(row, "key");
                ends.Add(key);
                if (ended.Contains(key)) continue;
                end = end ?? row;
                words.Add(new Word { State = Json.Text(row, "state") == "failed" ? "failed" : Json.Text(row, "state") == "unknown" ? "unknown" : "finished", Who = "Chaser", Words = Json.Text(row, "words"), Line = Json.Text(row, "title"), Session = Json.Text(row, "session"), Key = key });
            }
            bool first = !listening;
            needing = needs;
            ended = ends;
            broken = fails;
            listening = true;
            Answered(needs);
            if (first || (Visible && ContainsFocus && !IsSmall(level) && level != "strip")) return;  // open and in use, it's in front of you. Small, it has only just been pressed and shows nothing yet
            if (pageReady && (!Visible || IsSmall(level) || level == "strip" || stripFrom != null)) { Say(words); return; }
            // Notices aren't left out of screen shares the way this window is, so they only say what it's about if you've allowed captures.
            if (need != null && place.Needs)
            {
                string who = Who(value, Json.Text(need, "source"));
                string about = Json.Text(need, "session").Length > 0 ? Json.Text(need, "detail") : Json.Text(need, "title");
                Tell(fresh == 1 ? who + " needs you" : fresh + " things need you", place.Exclude || about.Length == 0 ? "Open Chaser to answer." : about);
            }
            else if (end != null && place.Ends && (!Visible || IsSmall(level))) Tell("Chaser: " + Json.Text(end, "words").ToLowerInvariant(), place.Exclude ? "Open Chaser to read it." : Json.Text(end, "title"));
        }

        void Paint(string next)
        {
            string key = next + badge;
            if (key == tone) return;
            tone = key;
            Color colour = next == "human" ? Color.FromArgb(240, 180, 90) : next == "live" ? Color.FromArgb(57, 230, 210) : next == "blocked" || next == "failed" ? Color.FromArgb(255, 107, 134) : next == "silent" ? Color.FromArgb(178, 190, 184) : Color.FromArgb(44, 92, 79);
            int border = colour.R | (colour.G << 8) | (colour.B << 16);
            Native.DwmSetWindowAttribute(Handle, 34, ref border, 4);
            using (var picture = new Bitmap(32, 32, PixelFormat.Format32bppArgb))
            {
                using (var g = Graphics.FromImage(picture))
                {
                    g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                    g.SmoothingMode = SmoothingMode.AntiAlias;
                    g.DrawIcon(baseIcon, new Rectangle(0, 0, 32, 32));
                    if (next != "idle")
                    {
                        using (var ring = new SolidBrush(Ink)) g.FillEllipse(ring, 16, 16, 16, 16);
                        using (var dot = new SolidBrush(colour)) g.FillEllipse(dot, 18, 18, 12, 12);
                    }
                }
                IntPtr handle = picture.GetHicon();
                Icon old = tray.Icon;
                tray.Icon = (Icon)Icon.FromHandle(handle).Clone();
                Native.DestroyIcon(handle);
                if (old != null && old != baseIcon) old.Dispose();
            }
            string words = next == "human" ? "needs you" + (badge.Length > 0 ? " (" + badge + ")" : "") : next == "live" ? "is working" : next == "blocked" ? "isn't answering" : next == "failed" ? "has something that failed" : next == "silent" ? "has no recent word from something" : "is ready";
            tray.Text = "Chaser " + words;
            waitingItem.Text = "Chaser " + words;
        }

        void Tell(string title, string text) { tray.ShowBalloonTip(6000, title, text, ToolTipIcon.None); }

        // --- The tray and the shortcuts --------------------------------------------------------------------

        void BuildTray()
        {
            var menu = new ContextMenuStrip();
            waitingItem = new ToolStripMenuItem("Chaser") { Enabled = false };
            menu.Items.Add(waitingItem);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Open", null, delegate { SetLevel("panel", true); Reveal(true); });
            menu.Items.Add("Fill the screen", null, delegate { SetLevel("full", true); Reveal(true); });
            menu.Items.Add("Bar", null, delegate { SetLevel("bar", true); Reveal(false); });
            menu.Items.Add("Just the face", null, delegate { SetLevel("mini", true); Reveal(false); });
            menu.Items.Add("Small, in a box", null, delegate { SetLevel("icon", true); Reveal(false); });
            menu.Items.Add("Small, at the side", null, delegate { SetLevel("side", true); Reveal(false); });
            menu.Items.Add("Nothing but this icon", null, delegate { SetLevel("rest", true); });
            menu.Items.Add("Hide", null, delegate { Conceal(true); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Stop everything Chaser is doing", null, delegate { StopAll(); });
            excludeItem = new ToolStripMenuItem("Leave out of screenshots and screen shares") { Checked = place.Exclude, CheckOnClick = true };
            excludeItem.CheckedChanged += delegate { place.Exclude = excludeItem.Checked; place.Save(); ApplyExclusion(); SendChoices(); };
            menu.Items.Add(excludeItem);
            if (options.Portable)  // elsewhere, whoever installed Chaser decides how it starts
            {
                startItem = new ToolStripMenuItem("Open when I sign in to Windows") { Checked = Startup.On, CheckOnClick = true };
                startItem.CheckedChanged += delegate { if (!Startup.Set(startItem.Checked)) Tell("Windows didn't save that", "Chaser will only open when you open it."); };
                menu.Items.Add(startItem);
            }
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Close the overlay", null, delegate { Quit(); });
            tray.ContextMenuStrip = menu;
            tray.Icon = baseIcon;
            tray.Text = "Chaser";
            tray.MouseClick += delegate(object sender, MouseEventArgs e) { if (e.Button == MouseButtons.Left) { if (Visible && level != "strip") Conceal(true); else Reveal(true); } };
            tray.BalloonTipClicked += delegate { if (waiting > 0 && (IsSmall(level) || level == "bar")) SetLevel("panel", false); Reveal(true); };
            tray.Visible = true;
        }

        void ApplyExclusion()
        {
            if (IsHandleCreated) Native.SetWindowDisplayAffinity(Handle, place.Exclude ? Native.WDA_EXCLUDEFROMCAPTURE : Native.WDA_NONE);
        }

        static readonly Dictionary<string, uint> NamedKeys = new Dictionary<string, uint> {
            { "SPACE", 0x20 }, { "PAUSE", 0x13 }, { "HOME", 0x24 }, { "END", 0x23 }, { "INSERT", 0x2D }, { "DELETE", 0x2E }, { "PAGEUP", 0x21 }, { "PAGEDOWN", 0x22 } };

        static bool Parse(string chord, out uint mods, out uint key)
        {
            mods = 0x4000;  // no repeat while held down
            key = 0;
            foreach (string raw in chord.Split('+'))
            {
                string part = raw.Trim().ToUpperInvariant();
                if (part == "CTRL") mods |= 2;
                else if (part == "ALT") mods |= 1;
                else if (part == "SHIFT") mods |= 4;
                else if (part == "WIN") mods |= 8;
                else if (NamedKeys.ContainsKey(part)) key = NamedKeys[part];
                else if (part.Length == 1 && (char.IsDigit(part[0]) || (part[0] >= 'A' && part[0] <= 'Z'))) key = part[0];
                else if (part.Length > 1 && part[0] == 'F') { int n; if (int.TryParse(part.Substring(1), out n) && n > 0 && n < 12) key = (uint)(0x6F + n); }
            }
            return key != 0 && (mods & 0xB) == 3;
        }

        /// <summary>Keys to hold with no letter among them: the Windows key with one or two of Ctrl, Alt and Shift.</summary>
        static bool HoldOnly(string chord, out uint mods)
        {
            uint key;
            Parse(chord, out mods, out key);
            mods &= 0xF;
            return key == 0 && (mods & 8) != 0 && mods != 8 && mods != 0xF;
        }

        volatile Dictionary<string, int> ownKeys = new Dictionary<string, int>();  // the ordinary keys in Chaser's own shortcuts, and no others

        string ChordOf(string name) { foreach (HotKey k in keys) if (k.Name == name) return k.Chord; return "the summon keys"; }

        /// <summary>Hold the summon, stop and talk keys. Take over is left alone until Chaser can use the mouse and keyboard.</summary>
        void HoldKeys()
        {
            foreach (HotKey old in keys) if (old.Held) Native.UnregisterHotKey(Handle, old.Id);
            keys.Clear();
            holdMods = 0;
            var own = new Dictionary<string, int>();
            int id = HotSummon;
            foreach (string name in new[] { "summon", "stop", "stop_fallback", "talk" })
            {
                string chord = Json.Text(service.Shortcuts, name);
                uint mods, key;
                var row = new HotKey { Id = id++, Name = name, Chord = chord };
                row.Held = chord.Length > 0 && Parse(chord, out mods, out key) && Native.RegisterHotKey(Handle, row.Id, mods, key);
                if (Parse(chord, out mods, out key)) own[chord.Substring(chord.LastIndexOf('+') + 1).ToLowerInvariant()] = (int)key;
                if (name == "talk" && !row.Held && HoldOnly(chord, out mods)) { holdMods = talkMods = mods; keys.Add(new HotKey { Id = 0, Name = name, Chord = chord, Held = true }); continue; }
                if (name == "talk" && row.Held) { Parse(chord, out mods, out key); talkKey = (int)key; talkMods = mods; }
                keys.Add(row);
            }
            ownKeys = own;
        }

        Dictionary<string, object> KeyRows()
        {
            var rows = new Dictionary<string, object>();
            foreach (HotKey k in keys) rows[k.Name] = new Dictionary<string, object> { { "chord", k.Chord }, { "held", k.Held } };
            return rows;
        }

        void StopAll()
        {
            if (!service.Known) return;
            Task.Factory.StartNew(delegate
            {
                int stopped = -1;
                try { stopped = service.StopEverything(); } catch (WebException) { } catch (IOException) { }
                Later(delegate
                {
                    if (stopped < 0) Tell("Chaser couldn't be reached", "Its service isn't answering, so nothing could be stopped from here.");
                    else if (stopped > 0) Tell("Chaser stopped", stopped == 1 ? "One task was stopped." : stopped + " tasks were stopped.");
                    else Tell("Nothing was running", "Chaser had nothing to stop.");
                    Send(new Dictionary<string, object> { { "type", "stopped" }, { "count", stopped } });
                });
            });
        }

        // --- The page -------------------------------------------------------------------------------------

        void Send(Dictionary<string, object> message) { Post(Json.Write(message)); }

        void Post(string json) { if (pageReady && view.CoreWebView2 != null) try { view.CoreWebView2.PostWebMessageAsJson(json); } catch (Exception) { } }

        void OnPage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            if (!OwnPage(e.Source)) return;
            var message = Json.Object(e.WebMessageAsJson);
            switch (Json.Text(message, "type"))
            {
                case "ready":
                    pageReady = true;
                    keptStill = false;
                    SendLevel();
                    SendChoices();
                    if (level == "rest") Conceal(false);
                    Send(new Dictionary<string, object> { { "type", "keys" }, { "keys", KeyRows() } });
                    lastPoll = DateTime.MinValue;
                    Poll();
                    break;
                case "level":
                    bool wasSmall = IsSmall(level) || level == "strip", passing = level == "strip";
                    if (passing) DropStrip();
                    SetLevel(Json.Text(message, "level"), !passing);  // opened from the strip, it goes back to resting when you're done
                    if (wasSmall && !IsSmall(level)) Reveal(true);  // the small sizes don't take the keyboard, so take it now
                    break;
                case "view": viewing = Json.Flag(message, "on", false) && level != "full"; Arrange(); break;
                case "drag": StartDrag(); break;
                case "hide": Conceal(true); break;
                case "peek": Peek(Json.Flag(message, "on", false)); break;
                case "small": if (IsSmall(Json.Text(message, "shape"))) { place.Small = Json.Text(message, "shape"); place.Save(); SendLevel(); } break;
                case "start": Reach(true); break;
                case "keys": RereadKeys(); break;
                case "talking": talking = Json.Flag(message, "on", false); HoldEscape(talking); break;
                case "strip": StripDown(); break;
                case "heard": HeardAfter(message); break;
                case "point": StartAim(); break;
                case "reach": Handy(); break;
                case "fit":
                    if (level == "ask") { askHeight = Math.Max(170, Math.Min(460, Json.Number(message, "height", askHeight))); Arrange(); }
                    else if (level == "strip") { stripHeight = Math.Max(60, Math.Min(150, Json.Number(message, "height", 60))); Arrange(); }
                    break;
                case "back": LeaveAsk(); break;
                case "laid": if (Json.Number(message, "change", 0) == change) Uncover(); break;
                case "choose": Choice(Json.Text(message, "what"), Json.Flag(message, "on", true)); break;
                case "sent": Sent(message); break;
                case "answered": Said(Json.Text(message, "key")); break;
                case "ears": if (Json.Flag(message, "warm", false)) ears.Warm(); else if (Json.Flag(message, "on", false)) ears.Start(); else ears.Stop(); break;
                case "lights": watchingKeys = Json.Flag(message, "on", false); break;
            }
        }

        // --- Commands from the terminal, ChaseOS or Personal Command -----------------------------------------

        public string Command(string line)
        {
            string answer = null;
            Invoke((Action)delegate { answer = Json.Write(Obey(Json.Object(line))); });
            return answer;
        }

        Dictionary<string, object> Obey(Dictionary<string, object> asked)
        {
            string act = Json.Text(asked, "do"), wanted = Json.Text(asked, "level");
            if (act == "show") { if (wanted.Length > 0) SetLevel(wanted, true); if (wanted != "rest") Reveal(Json.Flag(asked, "activate", false)); }
            else if (act == "hide") Conceal(true);
            else if (act == "toggle") { if (Visible) Conceal(true); else Reveal(false); }
            else if (act == "level") { SetLevel(wanted, true); if (level != "rest") Reveal(false); }
            else if (act == "capture") { excludeItem.Checked = !Json.Flag(asked, "visible", false); }
            else if (act == "summon") Summon();
            else if (act == "peek") Peek(Json.Flag(asked, "on", false));
            else if (act == "quit") BeginInvoke((Action)Quit);
            else if (act != "status") return new Dictionary<string, object> { { "ok", false }, { "message", "Unknown command" } };
            Native.RECT rect;
            Native.GetWindowRect(Handle, out rect);
            uint affinity;
            Native.GetWindowDisplayAffinity(Handle, out affinity);
            return new Dictionary<string, object> {
                { "ok", true }, { "pid", Process.GetCurrentProcess().Id }, { "level", level }, { "visible", Visible }, { "contact", contact }, { "page", pageReady },
                { "port", service.Port }, { "waiting", Math.Max(0, waiting) }, { "holding", waitingWords.Count }, { "busy", Busy() }, { "stepped_aside", yieldedFrom != null || hiddenForPresentation },
                { "covered", cover.Visible }, { "left_out_of_capture", affinity == Native.WDA_EXCLUDEFROMCAPTURE }, { "keys", KeyRows() }, { "screen", TargetScreen().DeviceName }, { "corner", place.Corner },
                { "scale", ScaleOf(TargetScreen()) }, { "bounds", new[] { rect.Left, rect.Top, rect.Right - rect.Left, rect.Bottom - rect.Top } },
                { "on_top", (Native.GetWindowLongPtr(Handle, Native.GWL_EXSTYLE).ToInt64() & 8) != 0 }, { "message", contact ? "" : reason.Length > 0 ? reason : service.Message } };
        }

        // --- Windows ------------------------------------------------------------------------------------------

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == Native.WM_HOTKEY)
            {
                int which = (int)m.WParam;
                if (which == HotLeave) { LeaveOff(); return; }
                if (which == HotSummon) Summon(); else if (which == HotTalk) Talk("down"); else if (which == HotCancel || which == HotCancel + 1) Talk("cancel"); else StopAll();
                return;
            }
            if (m.Msg == Native.WM_DPICHANGED) { if (!Held) BeginInvoke((Action)Arrange); return; }
            base.WndProc(ref m);
            if ((m.Msg == Native.WM_DISPLAYCHANGE || m.Msg == Native.WM_SETTINGCHANGE) && shown && !Held) Later(Arrange);
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (!quitting && e.CloseReason == CloseReason.UserClosing) { e.Cancel = true; Conceal(true); return; }  // Alt+F4 hides it
            base.OnFormClosing(e);
        }

        void Quit()
        {
            quitting = true;
            watch.Stop();
            held.Stop();
            strip.Stop();
            aim.Stop();
            Leave();
            if (veil != null) veil.Visible = false;
            HoldEscape(false);
            ears.Stop();
            foreach (HotKey k in keys) if (k.Held) Native.UnregisterHotKey(Handle, k.Id);
            if (hook != IntPtr.Zero) Native.UnhookWinEvent(hook);
            tray.Visible = false;
            tray.Dispose();
            view.Dispose();
            Application.Exit();
        }
    }

    /// <summary>Opening when you sign in to Windows: one line of your own account's settings, off until you turn it on.</summary>
    static class Startup
    {
        const string Run = @"Software\Microsoft\Windows\CurrentVersion\Run", Name = "Chaser";
        static string Line { get { return "\"" + Application.ExecutablePath + "\""; } }

        public static bool On
        {
            get
            {
                try { using (var key = Registry.CurrentUser.OpenSubKey(Run)) return key != null && string.Equals(key.GetValue(Name) as string, Line, StringComparison.OrdinalIgnoreCase); }
                catch (System.Security.SecurityException) { return false; }
                catch (UnauthorizedAccessException) { return false; }
            }
        }

        public static bool Set(bool on)
        {
            try
            {
                using (var key = Registry.CurrentUser.CreateSubKey(Run)) { if (on) key.SetValue(Name, Line); else key.DeleteValue(Name, false); }
                return true;
            }
            catch (System.Security.SecurityException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
            catch (IOException) { return false; }
        }
    }

    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            if (args.Length == 3 && args[0] == "--make-icon") return MakeIcon(args[1], args[2]);
            Options options = Options.Read(args);
            string channel = options.Channel();
            bool first;
            using (var only = new Mutex(true, "Local\\" + channel, out first))
            {
                if (!first) { Ask(channel, "{\"do\":\"show\",\"activate\":true}"); return 0; }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                var window = new Window(options);
                var listener = new Thread(delegate() { Listen(channel, window); }) { IsBackground = true };
                window.HandleCreated += delegate { if (!listener.IsAlive) listener.Start(); };
                Application.Run(window);
                GC.KeepAlive(only);
            }
            return 0;
        }

        static void Ask(string channel, string line)
        {
            try
            {
                using (var pipe = new NamedPipeClientStream(".", channel, PipeDirection.InOut))
                {
                    pipe.Connect(3000);
                    byte[] data = Encoding.UTF8.GetBytes(line + "\n");
                    pipe.Write(data, 0, data.Length);
                    pipe.ReadByte();
                }
            }
            catch (TimeoutException) { }
            catch (IOException) { }
        }

        /// <summary>Commands arrive on a pipe only this Windows account can open. They move the window; none can read work or approve it.</summary>
        static void Listen(string channel, Window window)
        {
            var rules = new PipeSecurity();
            rules.AddAccessRule(new PipeAccessRule(WindowsIdentity.GetCurrent().User, PipeAccessRights.FullControl, AccessControlType.Allow));
            rules.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid, null), PipeAccessRights.FullControl, AccessControlType.Deny));
            while (!window.IsDisposed)
            {
                try
                {
                    using (var pipe = new NamedPipeServerStream(channel, PipeDirection.InOut, 1, PipeTransmissionMode.Byte, PipeOptions.None, 4096, 4096, rules))
                    {
                        pipe.WaitForConnection();
                        var line = new List<byte>();
                        int next;
                        while (line.Count < 4096 && (next = pipe.ReadByte()) >= 0 && next != 10) line.Add((byte)next);
                        byte[] reply = Encoding.UTF8.GetBytes(window.Command(Encoding.UTF8.GetString(line.ToArray())) + "\n");
                        pipe.Write(reply, 0, reply.Length);
                        pipe.WaitForPipeDrain();
                    }
                }
                catch (IOException) { Thread.Sleep(200); }
                catch (UnauthorizedAccessException) { return; }
                catch (InvalidOperationException) { return; }
            }
        }

        /// <summary>Used by the build: the program's own icon, from the approved Chaser picture.</summary>
        static int MakeIcon(string source, string target)
        {
            int[] sizes = { 16, 24, 32, 48, 64, 256 };
            var images = new List<byte[]>();
            using (var picture = new Bitmap(source))
            {
                // Chaser's head, cropped as the page crops it: at 16 pixels the whole figure is only a smudge.
                int side = (int)(Math.Min(picture.Width, picture.Height) / 1.95);
                var middle = new Rectangle((int)((picture.Width - side) * 0.53), (int)((picture.Height - side) * 0.12), side, side);
                foreach (int size in sizes)
                using (var small = new Bitmap(size, size, PixelFormat.Format32bppArgb))
                {
                    using (var g = Graphics.FromImage(small))
                    {
                        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                        g.DrawImage(picture, new Rectangle(0, 0, size, size), middle, GraphicsUnit.Pixel);
                    }
                    using (var memory = new MemoryStream()) { small.Save(memory, ImageFormat.Png); images.Add(memory.ToArray()); }
                }
            }
            using (var file = new BinaryWriter(File.Create(target)))
            {
                file.Write((short)0); file.Write((short)1); file.Write((short)sizes.Length);
                int at = 6 + 16 * sizes.Length;
                for (int i = 0; i < sizes.Length; i++)
                {
                    file.Write((byte)(sizes[i] % 256)); file.Write((byte)(sizes[i] % 256)); file.Write((byte)0); file.Write((byte)0);
                    file.Write((short)1); file.Write((short)32); file.Write(images[i].Length); file.Write(at);
                    at += images[i].Length;
                }
                foreach (byte[] image in images) file.Write(image);
            }
            return 0;
        }
    }
}
