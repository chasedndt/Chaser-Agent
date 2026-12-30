// Installing and removing Chaser on Windows. One program, two jobs:
//
//   Chaser-Setup.exe      carries Chaser inside it, and puts it in your own account. No administrator is needed.
//   Uninstall Chaser.exe  the same program with nothing inside, kept in Chaser's folder. It takes Chaser off again.
//
// It only ever deletes files it put there. Your settings, memories and work live somewhere else, and stay unless you
// tick the box; then they go to the Recycle Bin.
//
//   /quiet            ask nothing and show nothing; the exit code says how it went
//   /folder FOLDER    somewhere other than %LOCALAPPDATA%\Programs\Chaser
//   /files-only       no Start menu entry and nothing in Windows' list of apps
//   /no-open          don't open Chaser afterwards
//
// Written for the C# 5 compiler inside Windows, like the overlay. See docs/01_Product/Chaser-Agent-Desktop-Overlay.md.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.IO.Compression;
using System.IO.Pipes;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Chaser Setup")]
[assembly: AssemblyProduct("Chaser Agent")]
[assembly: AssemblyCompany("ChaseOS Ltd.")]
[assembly: AssemblyDescription("Installs or removes Chaser")]
[assembly: AssemblyVersion("0.2.1.0")]

namespace Chaser.Setup
{
    /// <summary>Something went wrong that the person can do something about. The message says what.</summary>
    sealed class Problem : Exception { public Problem(string message) : base(message) { } }

    sealed class Ask
    {
        public bool Quiet, FilesOnly, NoOpen, Remove, Moved;
        public string Folder;

        public static Ask Read(string[] args)
        {
            var found = new Ask { Folder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "Chaser") };
            for (int i = 0; i < args.Length; i++)
            {
                string arg = args[i].ToLowerInvariant();
                if (arg == "/quiet") found.Quiet = true;
                else if (arg == "/files-only") found.FilesOnly = true;
                else if (arg == "/no-open") found.NoOpen = true;
                else if (arg == "/moved") found.Moved = true;
                else if (arg == "/folder" && i + 1 < args.Length) found.Folder = Path.GetFullPath(args[++i]);
                else throw new Problem("Chaser Setup doesn't know \"" + args[i] + "\".");
            }
            return found;
        }
    }

    /// <summary>The work itself. No windows in here, so /quiet does exactly what the window does.</summary>
    static class Work
    {
        const string Payload = "chaser.zip", Listed = "installed.txt", Program = "Chaser.exe", Remover = "Uninstall Chaser.exe";
        const string Apps = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\Chaser", Run = @"Software\Microsoft\Windows\CurrentVersion\Run";

        public static bool Carries { get { return Array.IndexOf(Assembly.GetExecutingAssembly().GetManifestResourceNames(), Payload) >= 0; } }
        static string Shortcut { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Chaser.lnk"); } }

        public static string Version()
        {
            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("version.txt"))
            {
                if (stream == null) return "";
                using (var reader = new StreamReader(stream)) return reader.ReadToEnd().Trim();
            }
        }

        public static bool Installed(string folder) { return File.Exists(Path.Combine(folder, Listed)); }

        // --- Installing: beside the old one first, then changed over, so a failure leaves what you had. ---

        public static void Install(Ask ask, Action<int, string> tell)
        {
            string folder = ask.Folder, fresh = Beside(folder, ".new"), old = Beside(folder, ".old");
            bool update = Installed(folder);
            if (Directory.Exists(folder) && !update && Directory.GetFileSystemEntries(folder).Length > 0)
                throw new Problem(folder + " already has something else in it. Move that first, or choose another folder with /folder.");
            tell(2, "Unpacking Chaser");
            try { Unpack(fresh, tell); } catch (Exception) { Clear(fresh); throw; }
            if (update)
            {
                tell(88, "Closing the Chaser you have");
                Close(folder);
                try { Directory.Move(folder, old); }
                catch (IOException) { Clear(fresh); throw new Problem("Chaser is still busy, so it wasn't changed. Close it from its icon by the clock, then try again."); }
                catch (UnauthorizedAccessException) { Clear(fresh); throw new Problem("Windows wouldn't let Chaser be replaced, so it wasn't changed. Close it, then try again."); }
            }
            else if (Directory.Exists(folder)) Directory.Delete(folder);
            try { Directory.Move(fresh, folder); }
            catch (Exception) { if (update && !Directory.Exists(folder)) Directory.Move(old, folder); throw; }
            tell(94, "Finishing");
            Clear(old);
            GiveBack(old, folder);
            if (!ask.FilesOnly) Tell(folder);
            tell(100, "Ready");
        }

        /// <summary>The list of what will be here is written before any of it, so a try that stops half way can be cleared exactly.</summary>
        static void Unpack(string target, Action<int, string> tell)
        {
            var wanted = new List<KeyValuePair<string, ZipArchiveEntry>>();
            string root = Path.GetFullPath(target) + "\\";
            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(Payload))
            using (var zip = new ZipArchive(stream, ZipArchiveMode.Read))
            {
                foreach (ZipArchiveEntry entry in zip.Entries)
                {
                    int cut = entry.FullName.IndexOf('/');  // everything sits in one folder named for Chaser
                    string name = entry.FullName.Substring(cut + 1).Replace('/', '\\');
                    if (cut < 0 || name.Length == 0 || name.EndsWith("\\", StringComparison.Ordinal)) continue;
                    if (!Path.GetFullPath(Path.Combine(root, name)).StartsWith(root, StringComparison.OrdinalIgnoreCase)) throw new Problem("This download is damaged. Get it again.");
                    wanted.Add(new KeyValuePair<string, ZipArchiveEntry>(name, entry));
                }
                Directory.CreateDirectory(target);
                File.WriteAllLines(Path.Combine(target, Listed), wanted.ConvertAll(delegate(KeyValuePair<string, ZipArchiveEntry> one) { return one.Key; }), new UTF8Encoding(false));
                for (int done = 0; done < wanted.Count; done++)
                {
                    string place = Path.Combine(root, wanted[done].Key);
                    Directory.CreateDirectory(Path.GetDirectoryName(place));
                    wanted[done].Value.ExtractToFile(place, true);
                    if (done % 40 == 0) tell(2 + 84 * done / wanted.Count, "Unpacking Chaser");
                }
            }
        }

        /// <summary>The Start menu, and Windows' own list of apps, so it can be removed like any other.</summary>
        static void Tell(string folder)
        {
            string program = Path.Combine(folder, Program);
            try
            {
                Type kind = Type.GetTypeFromProgID("WScript.Shell");
                object shell = Activator.CreateInstance(kind);
                object link = kind.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { Shortcut });
                foreach (var pair in new Dictionary<string, object> { { "TargetPath", program }, { "WorkingDirectory", folder }, { "Description", "Chaser, your own AI agent" } })
                    link.GetType().InvokeMember(pair.Key, BindingFlags.SetProperty, null, link, new[] { pair.Value });
                link.GetType().InvokeMember("Save", BindingFlags.InvokeMethod, null, link, null);
                Marshal.ReleaseComObject(link);
                Marshal.ReleaseComObject(shell);
            }
            catch (Exception) { }  // Chaser works without it, and the window says where it is
            long size = 0;
            foreach (string file in Directory.GetFiles(folder, "*", SearchOption.AllDirectories)) size += new FileInfo(file).Length;
            using (var key = Registry.CurrentUser.CreateSubKey(Apps))
            {
                key.SetValue("DisplayName", "Chaser");
                key.SetValue("DisplayVersion", Version());
                key.SetValue("Publisher", "ChaseOS Ltd.");
                key.SetValue("DisplayIcon", program);
                key.SetValue("InstallLocation", folder);
                key.SetValue("UninstallString", "\"" + Path.Combine(folder, Remover) + "\"");
                key.SetValue("QuietUninstallString", "\"" + Path.Combine(folder, Remover) + "\" /quiet");
                key.SetValue("URLInfoAbout", "https://github.com/chasedndt/Chaser-Agent");
                key.SetValue("EstimatedSize", (int)(size / 1024), RegistryValueKind.DWord);
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            }
        }

        // --- Closing the running one: its window over its own pipe, then its service. ---

        static void Close(string folder)
        {
            string home = Home(folder);
            if (home.Length > 0) Quit(home);
            string python = Path.Combine(folder, "python", "python.exe");
            if (!File.Exists(python)) return;
            var start = new ProcessStartInfo(python, "-X utf8 -m chaser_agent.chaser_cli gateway stop") { UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Path.GetTempPath() };
            start.EnvironmentVariables["PYTHONPATH"] = Path.Combine(folder, "app", "src");
            start.EnvironmentVariables.Remove("PYTHONHOME");
            try { using (var process = Process.Start(start)) if (!process.WaitForExit(180000)) process.Kill(); }
            catch (System.ComponentModel.Win32Exception) { }
            catch (InvalidOperationException) { }
        }

        /// <summary>Where this copy keeps settings and work, from its own portable.json.</summary>
        static string Home(string folder)
        {
            try
            {
                Match found = Regex.Match(File.ReadAllText(Path.Combine(folder, "portable.json")), "\"home\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");
                string home = found.Success ? Environment.ExpandEnvironmentVariables(found.Groups[1].Value.Replace("\\\\", "\\")) : "";
                return Path.IsPathRooted(home) ? Path.GetFullPath(home).TrimEnd('\\') : "";
            }
            catch (IOException) { return ""; }
            catch (UnauthorizedAccessException) { return ""; }
        }

        static void Quit(string home)
        {
            var name = new StringBuilder("chaser-overlay-");
            using (var sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(Encoding.UTF8.GetBytes(home.ToLowerInvariant()));
                for (int i = 0; i < 8; i++) name.Append(hash[i].ToString("x2"));
            }
            try
            {
                using (var pipe = new NamedPipeClientStream(".", name.ToString(), PipeDirection.InOut))
                {
                    pipe.Connect(1500);
                    byte[] line = Encoding.UTF8.GetBytes("{\"do\":\"quit\"}\n");
                    pipe.Write(line, 0, line.Length);
                    pipe.ReadByte();
                }
                Thread.Sleep(1500);
            }
            catch (TimeoutException) { }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        // --- Removing. ---

        public static string Kept(string folder)
        {
            string home = Home(folder);
            bool ours = home.Length > 0 && (File.Exists(Path.Combine(home, "settings.json")) || File.Exists(Path.Combine(home, "overlay.json")));
            return ours ? home : "";
        }

        public static void Remove(Ask ask, bool andWork, Action<int, string> tell)
        {
            string folder = ask.Folder, kept = Kept(folder), program = "\"" + Path.Combine(folder, Program) + "\"";
            if (!Installed(folder)) throw new Problem("Chaser isn't installed in " + folder + ".");
            tell(10, "Closing Chaser");
            Close(folder);
            tell(45, "Removing Chaser");
            string old = Beside(folder, ".old");
            try { Directory.Move(folder, old); }
            catch (IOException) { throw new Problem("Chaser is still busy, so nothing was removed. Close it from its icon by the clock, then try again."); }
            catch (UnauthorizedAccessException) { throw new Problem("Windows wouldn't let Chaser be removed. Close it, then try again."); }
            Clear(old);
            GiveBack(old, folder);
            if (andWork && kept.Length > 0)
            {
                tell(80, "Moving your settings and work to the Recycle Bin");
                Microsoft.VisualBasic.FileIO.FileSystem.DeleteDirectory(kept, Microsoft.VisualBasic.FileIO.UIOption.OnlyErrorDialogs, Microsoft.VisualBasic.FileIO.RecycleOption.SendToRecycleBin);
            }
            if (!ask.FilesOnly)
            {
                using (var run = Registry.CurrentUser.OpenSubKey(Run, true))
                    if (run != null && string.Equals(run.GetValue("Chaser") as string, program, StringComparison.OrdinalIgnoreCase)) run.DeleteValue("Chaser", false);
                bool listed;
                using (var key = Registry.CurrentUser.OpenSubKey(Apps)) listed = key != null && string.Equals(key.GetValue("InstallLocation") as string, folder, StringComparison.OrdinalIgnoreCase);
                if (listed)
                {
                    Registry.CurrentUser.DeleteSubKeyTree(Apps, false);
                    try { File.Delete(Shortcut); } catch (IOException) { }
                }
            }
            tell(100, "Done");
        }

        /// <summary>A name next to Chaser's folder that's free to use. One left by an earlier try is cleared; anybody else's is passed over.</summary>
        static string Beside(string folder, string end)
        {
            for (int n = 0; ; n++)
            {
                string place = folder + end + (n == 0 ? "" : n.ToString());
                if (Installed(place)) Clear(place);
                if (!Directory.Exists(place) && !File.Exists(place)) return place;
            }
        }

        /// <summary>Delete what's on a folder's own list, what Python cached beside it, and folders left empty. Nothing else, ever.</summary>
        static void Clear(string folder)
        {
            string list = Path.Combine(folder, Listed), root = Path.GetFullPath(folder) + "\\";
            if (!File.Exists(list)) return;
            var left = new List<string>();
            foreach (string name in File.ReadAllLines(list))
            {
                string file = Path.GetFullPath(Path.Combine(root, name));
                if (!file.StartsWith(root, StringComparison.OrdinalIgnoreCase)) continue;
                try { File.Delete(file); } catch (DirectoryNotFoundException) { } catch (IOException) { left.Add(name); } catch (UnauthorizedAccessException) { left.Add(name); }
            }
            foreach (string cache in Directory.GetDirectories(folder, "__pycache__", SearchOption.AllDirectories)) try { Directory.Delete(cache, true); } catch (IOException) { } catch (UnauthorizedAccessException) { }
            if (left.Count > 0) File.WriteAllLines(list, left, new UTF8Encoding(false)); else File.Delete(list);  // still on the list, so the next try finishes it
            Prune(folder);
        }

        /// <summary>Files you put in Chaser's folder yourself go back where they were.</summary>
        static void GiveBack(string old, string folder)
        {
            if (!Directory.Exists(old)) return;
            var ours = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { Listed };
            if (Installed(old)) ours.UnionWith(File.ReadAllLines(Path.Combine(old, Listed)));
            foreach (string file in Directory.GetFiles(old, "*", SearchOption.AllDirectories))
            {
                string name = file.Substring(old.Length + 1), place = Path.Combine(folder, name);
                if (ours.Contains(name) || File.Exists(place)) continue;
                Directory.CreateDirectory(Path.GetDirectoryName(place));
                File.Move(file, place);
            }
            Prune(old);
        }

        static void Prune(string folder)
        {
            foreach (string inner in Directory.GetDirectories(folder)) Prune(inner);
            if (Directory.GetFileSystemEntries(folder).Length == 0) try { Directory.Delete(folder); } catch (IOException) { }
        }

        public static void Open(string folder)
        {
            try { Process.Start(new ProcessStartInfo(Path.Combine(folder, Program)) { UseShellExecute = true, WorkingDirectory = folder }); }
            catch (System.ComponentModel.Win32Exception) { }
        }

        /// <summary>The part of Windows that draws Chaser's pages. Windows 11 has it; some Windows 10 computers don't.</summary>
        public static bool HasWebView()
        {
            const string id = @"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}";
            foreach (var place in new[] { Tuple.Create(Registry.LocalMachine, @"SOFTWARE\WOW6432Node\" + id), Tuple.Create(Registry.LocalMachine, @"SOFTWARE\" + id), Tuple.Create(Registry.CurrentUser, @"Software\" + id) })
                using (var key = place.Item1.OpenSubKey(place.Item2))
                {
                    string version = key == null ? null : key.GetValue("pv") as string;
                    if (!string.IsNullOrEmpty(version) && version != "0.0.0.0") return true;
                }
            return false;
        }
    }

    /// <summary>One window, in Chaser's own green, with Chaser in it and one thing to press.</summary>
    sealed class Page : Form
    {
        static readonly Color Ink = Color.FromArgb(18, 59, 49), Cream = Color.FromArgb(248, 242, 226), Quiet = Color.FromArgb(193, 208, 197), Mint = Color.FromArgb(164, 242, 201), OnMint = Color.FromArgb(10, 43, 34);
        readonly Ask ask;
        readonly Label title = new Label(), words = new Label();
        readonly Button go = new Button();
        readonly LinkLabel other = new LinkLabel();
        readonly CheckBox work = new CheckBox();
        readonly Image picture;
        readonly float scale;
        const int Words = 150, WordsOverBox = 84, WordsOverLine = 40;  // the words stop short of the tick box or the line under them, which they'd otherwise cover
        int percent = -1;
        Action next;
        public int Result = 2;  // closed without finishing

        public Page(Ask ask)
        {
            this.ask = ask;
            using (Graphics g = CreateGraphics()) scale = g.DpiX / 96f;
            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("chaser.png")) if (stream != null) picture = Image.FromStream(new MemoryStream(Read(stream)));
            Text = ask.Remove ? "Remove Chaser" : "Chaser Setup";
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            AutoScaleMode = AutoScaleMode.None;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(S(720), S(400));
            BackColor = Ink;
            ForeColor = Cream;
            DoubleBuffered = true;
            int left = S(352), width = S(332);
            Put(title, left - S(4), S(52), width, S(84), 23f, FontStyle.Bold, Cream);  // big type sits further in than small type, so it starts further out
            title.TextAlign = ContentAlignment.BottomLeft;
            Put(words, left, S(150), width, S(Words), 10.5f, FontStyle.Regular, Quiet);
            work.SetBounds(left, S(240), width, S(48));
            work.Font = Face(9.5f, FontStyle.Regular);
            work.ForeColor = Cream;
            work.Visible = false;
            go.SetBounds(left, S(312), S(168), S(42));
            go.FlatStyle = FlatStyle.Flat;
            go.FlatAppearance.BorderSize = 0;
            go.BackColor = Mint;
            go.ForeColor = OnMint;
            go.Font = Face(10.5f, FontStyle.Bold);
            go.Click += delegate { if (next != null) next(); };
            other.SetBounds(left + S(188), S(323), S(150), S(24));
            other.Font = Face(10f, FontStyle.Regular);
            other.LinkColor = other.ActiveLinkColor = other.VisitedLinkColor = Quiet;
            other.LinkBehavior = LinkBehavior.HoverUnderline;
            other.LinkClicked += delegate { Close(); };
            Controls.AddRange(new Control[] { title, words, work, go, other });
            AcceptButton = go;
            if (ask.Remove) StartRemoving(); else StartInstalling();
        }

        int S(int value) { return (int)Math.Round(value * scale); }
        static Font Face(float size, FontStyle style)
        {
            var wanted = new Font(size > 16 ? "Segoe UI Variable Display" : "Segoe UI Variable Text", size, style);
            return wanted.Name.StartsWith("Segoe UI Variable", StringComparison.Ordinal) ? wanted : new Font("Segoe UI", size, style);
        }
        static byte[] Read(Stream stream) { using (var memory = new MemoryStream()) { stream.CopyTo(memory); return memory.ToArray(); } }
        void Put(Label label, int x, int y, int w, int h, float size, FontStyle style, Color colour) { label.SetBounds(x, y, w, h); label.Font = Face(size, style); label.ForeColor = colour; label.UseMnemonic = false; }
        void Say(string head, string text, string press, string aside, Action act) { title.Text = head; words.Text = text; go.Text = press; go.Visible = press.Length > 0; other.Text = aside; other.Visible = aside.Length > 0; next = act; }

        void StartInstalling()
        {
            bool update = Work.Installed(ask.Folder);
            Say(update ? "Update Chaser" : "Meet Chaser",
                update ? "Your settings, memories and work stay as they are. Chaser closes while it's replaced."
                       : "Your own AI agent, on your own computer. It asks before it sends, buys, posts or deletes, and keeps a record of what it did.\r\n\r\nIt installs for you only. No administrator is needed.",
                update ? "Update" : "Install Chaser", "Not now", delegate { Do(delegate(Action<int, string> tell) { Work.Install(ask, tell); }, Installed); });
        }

        void Installed()
        {
            Result = 0;
            if (Work.HasWebView()) Say("Chaser is ready", "It opens at the top right of your screen and stays with you in every app.\r\n\r\nHold Ctrl and the Windows key to talk to it. You'll find it in the Start menu too.", "Open Chaser", "Close", delegate { if (!ask.NoOpen) Work.Open(ask.Folder); Close(); });
            else Say("One more thing", "Chaser needs Microsoft Edge WebView2, a free part of Windows that isn't on this computer yet. Get it from Microsoft, then open Chaser from the Start menu.", "Get it from Microsoft", "Close",
                delegate { Process.Start(new ProcessStartInfo("https://developer.microsoft.com/microsoft-edge/webview2/") { UseShellExecute = true }); });
        }

        void StartRemoving()
        {
            string kept = Work.Kept(ask.Folder);
            Say("Remove Chaser?", kept.Length > 0 ? "Your settings, memories and work stay on this computer unless you tick the box." : "This takes Chaser off this computer.", "Remove Chaser", "Keep it",
                delegate { bool all = work.Checked; Do(delegate(Action<int, string> tell) { Work.Remove(ask, all, tell); }, delegate { Result = 0; Say("Chaser is gone", all ? "Your settings and work are in the Recycle Bin." : kept.Length > 0 ? "Your settings and work are still in " + kept + "." : "", "Close", "", delegate { Close(); }); }); });
            work.Text = "Also put my settings, memories and work in the Recycle Bin";
            work.Visible = kept.Length > 0;
            if (kept.Length > 0) words.Height = S(WordsOverBox);
        }

        void Do(Action<Action<int, string>> act, Action after)
        {
            work.Visible = false;
            Say(ask.Remove ? "Removing Chaser" : "Installing Chaser", "", "", "", null);
            percent = 0;
            words.Height = S(WordsOverLine);
            ControlBox = false;
            var thread = new Thread(delegate()
            {
                string wrong = null;
                try { act(delegate(int at, string text) { BeginInvoke((Action)delegate { percent = at; words.Text = text; Invalidate(); }); }); }
                catch (Problem problem) { wrong = problem.Message; }
                catch (IOException problem) { wrong = problem.Message; }
                catch (UnauthorizedAccessException problem) { wrong = problem.Message; }
                catch (Exception problem) { wrong = "Something went wrong: " + problem.Message; }
                BeginInvoke((Action)delegate
                {
                    percent = -1;
                    words.Height = S(Words);
                    ControlBox = true;
                    if (wrong == null) after(); else { Result = 1; Say("That didn't work", wrong, "Try again", "Close", delegate { Do(act, after); }); }
                    Invalidate();
                });
            }) { IsBackground = false };
            thread.SetApartmentState(ApartmentState.STA);
            thread.Start();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            Graphics g = e.Graphics;
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            var scene = new Rectangle(0, 0, S(316), ClientSize.Height);
            using (var floor = new LinearGradientBrush(scene, Color.FromArgb(0, 1, 5), Color.FromArgb(48, 71, 75), 90f)) g.FillRectangle(floor, scene);
            if (picture != null)
            {
                float fill = Math.Max(scene.Width / (float)picture.Width, scene.Height / (float)picture.Height);
                float w = picture.Width * fill, h = picture.Height * fill;
                g.SetClip(scene);
                g.DrawImage(picture, (scene.Width - w) / 2, (scene.Height - h) / 2, w, h);
                g.ResetClip();
            }
            if (percent < 0) return;
            var line = new Rectangle(S(352), S(196), S(332), S(3));
            using (var track = new SolidBrush(Color.FromArgb(44, 92, 79))) g.FillRectangle(track, line);
            using (var done = new SolidBrush(Mint)) g.FillRectangle(done, line.X, line.Y, line.Width * percent / 100, line.Height);
        }
    }

    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            Ask ask;
            try { ask = Ask.Read(args); } catch (Problem problem) { Console.Error.WriteLine(problem.Message); return 2; }
            ask.Remove = !Work.Carries;
            if (ask.Remove && !ask.Moved) return FromElsewhere(ask);
            if (ask.Quiet)
            {
                Action<int, string> silent = delegate { };
                try { if (ask.Remove) Work.Remove(ask, false, silent); else { Work.Install(ask, silent); if (!ask.NoOpen) Work.Open(ask.Folder); } return 0; }
                catch (Exception problem) { Console.Error.WriteLine(problem.Message); return 1; }
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            var page = new Page(ask);
            Application.Run(page);
            return page.Result;
        }

        /// <summary>A program can't delete the folder it's running from, so removing is done by a copy in the temporary folder.</summary>
        static int FromElsewhere(Ask ask)
        {
            string here = Path.GetDirectoryName(Application.ExecutablePath);
            string copy = Path.Combine(Path.GetTempPath(), "Remove-Chaser-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".exe");
            File.Copy(Application.ExecutablePath, copy);
            string line = "/moved /folder \"" + here + "\"" + (ask.Quiet ? " /quiet" : "") + (ask.FilesOnly ? " /files-only" : "");
            using (var process = Process.Start(new ProcessStartInfo(copy, line) { UseShellExecute = false, WorkingDirectory = Path.GetTempPath() }))
            {
                return 0;  // this one has to end before its folder can go
            }
        }
    }
}
