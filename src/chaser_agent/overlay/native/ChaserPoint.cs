// Pointing Chaser at something: the outline that shows what's under the pointer, choosing it with a click instead of a drag,
// and knowing when it's a bad moment to come back on screen.
//
// Nothing here sends anything. Letting go, or clicking, only tells the page what you chose, and the page shows it as a chip you
// can take off again. Written for the C# 5 compiler inside Windows.

using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace Chaser.Overlay
{
    /// <summary>Whether something is going on that a window shouldn't step into.</summary>
    static class Moment
    {
        [DllImport("ntdll.dll")] static extern int NtQueryWnfStateData(ref ulong name, IntPtr type, IntPtr scope, out uint stamp, out uint value, ref uint size);

        /// <summary>Do not disturb, and a focus session, which turns it on. Windows has no published way to ask, so not knowing counts as off.</summary>
        public static bool DoNotDisturb()
        {
            try
            {
                ulong name = 0x0D83063EA3BF1C75;  // where Windows keeps the setting: 0 off, 1 priority only, 2 alarms only
                uint stamp, value, size = 4;
                return NtQueryWnfStateData(ref name, IntPtr.Zero, IntPtr.Zero, out stamp, out value, ref size) == 0 && size == 4 && (value == 1 || value == 2);
            }
            catch (EntryPointNotFoundException) { return false; }
            catch (DllNotFoundException) { return false; }
        }

        // The bars that meeting apps and browsers show while they share a screen. Windows has no list of who is sharing.
        static readonly string[] SharingBars = { "is sharing your screen", "is sharing a window", "is sharing a tab", "is sharing this tab", "zoom share toolbar", "zoom share statusbar", "sharing control bar", "you are sharing", "you're sharing" };

        public static bool Sharing()
        {
            bool found = false;
            Native.EnumWindows(delegate(IntPtr hwnd, IntPtr _)
            {
                if (!Native.IsWindowVisible(hwnd)) return true;
                var text = new StringBuilder(200);
                if (Native.GetWindowText(hwnd, text, text.Capacity) <= 0) return true;
                string title = text.ToString().ToLowerInvariant();
                foreach (string bar in SharingBars) if (title.Contains(bar)) { found = true; return false; }
                return true;
            }, IntPtr.Zero);
            return found;
        }
    }

    /// <summary>The line round what you're about to choose, with its name. Clicks go straight through it and it never takes the keyboard.</summary>
    sealed class Outline : Form
    {
        [DllImport("user32.dll")] static extern bool SetLayeredWindowAttributes(IntPtr hwnd, uint key, byte alpha, uint flags);
        static readonly Color Ink = Color.FromArgb(18, 59, 49), Words = Color.FromArgb(248, 242, 226), Quiet = Color.FromArgb(201, 214, 205), Live = Color.FromArgb(116, 240, 210), No = Color.FromArgb(255, 140, 158);
        string name = "", about = "", hint = "", shown = "";
        Rectangle card, ring;
        int thick;
        Color line = Live;
        float scale = 1;

        public Outline()
        {
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = false;
            AutoScaleMode = AutoScaleMode.None;
            DoubleBuffered = true;
            Text = "Chaser is pointing";
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        protected override CreateParams CreateParams
        {
            get { CreateParams made = base.CreateParams; made.ExStyle |= 0x8 | 0x20 | 0x80 | 0x80000 | 0x08000000; return made; }  // on top, clicks pass through, not in Alt+Tab, never active
        }

        protected override void OnHandleCreated(EventArgs e) { base.OnHandleCreated(e); SetLayeredWindowAttributes(Handle, 0, 255, 2); }

        Font Big { get { return new Font("Segoe UI Semibold", 15 * scale, GraphicsUnit.Pixel); } }
        Font Small { get { return new Font("Segoe UI", 12.5f * scale, GraphicsUnit.Pixel); } }

        /// <summary>
        /// A thing gets a whole frame. A whole window, which Chaser is only told about, gets its corners. What can't be used is drawn in
        /// short dashes, so it doesn't rest on colour. With no name there's no card: while you carry Chaser, Chaser itself says what it is.
        /// </summary>
        public void Round(Rectangle target, string name, string about, string hint, bool cornersOnly, bool usable, double size, Rectangle area, bool leftOut)
        {
            string key = target + name + about + hint + cornersOnly + usable + size;
            if (Visible && key == shown) return;
            shown = key;
            this.name = name; this.about = about; this.hint = hint;
            scale = (float)size;
            line = !usable ? No : cornersOnly ? Words : Live;
            thick = Math.Max(5, (int)Math.Round(5 * scale));
            int pad = (int)(11 * scale), wide = 0, high = pad * 2 - (int)(4 * scale);
            using (var big = Big)
            using (var small = Small)
            {
                foreach (string text in new[] { name, about, hint })
                {
                    if (text.Length == 0) continue;
                    Size need = TextRenderer.MeasureText(text, text == name ? big : small, Size.Empty, TextFormatFlags.NoPrefix);
                    wide = Math.Max(wide, need.Width);
                    high += need.Height;
                }
            }
            wide = Math.Min(wide + pad * 2, Math.Min((int)(420 * scale), area.Width));
            bool labelled = name.Length > 0;
            var frame = Rectangle.Intersect(Rectangle.Inflate(target, thick, thick), area);
            int y = frame.Top - high - thick, x = Math.Max(area.Left, Math.Min(frame.Left, area.Right - wide));
            if (y < area.Top) y = frame.Bottom + thick + high <= area.Bottom ? frame.Bottom + thick : frame.Top + thick * 3;  // above it, else below, else inside
            var box = labelled ? new Rectangle(x, y, wide, high) : Rectangle.Empty;
            var all = labelled ? Rectangle.Union(frame, box) : frame;
            frame.Offset(-all.Left, -all.Top);
            if (labelled) box.Offset(-all.Left, -all.Top);
            card = box;
            ring = frame;
            var shape = new Region(Rectangle.Empty);
            int reach = cornersOnly ? Math.Min(Math.Min(frame.Width, frame.Height) / 3, (int)(46 * scale)) : 0;
            if (reach == 0) { shape.Union(frame); shape.Exclude(Rectangle.Inflate(frame, -thick, -thick)); }
            else
            {
                foreach (int side in new[] { frame.Left, frame.Right - reach }) foreach (int end in new[] { frame.Top, frame.Bottom - thick }) shape.Union(new Rectangle(side, end, reach, thick));
                foreach (int side in new[] { frame.Left, frame.Right - thick }) foreach (int end in new[] { frame.Top, frame.Bottom - reach }) shape.Union(new Rectangle(side, end, thick, reach));
            }
            if (!usable)
            {
                int dash = Math.Max((int)(14 * scale), Math.Max(frame.Width, frame.Height) / 120);
                shape.MakeEmpty();
                for (int at = 0; at < frame.Width; at += dash * 2) foreach (int end in new[] { frame.Top, frame.Bottom - thick }) shape.Union(new Rectangle(frame.Left + at, end, Math.Min(dash, frame.Width - at), thick));
                for (int at = 0; at < frame.Height; at += dash * 2) foreach (int side in new[] { frame.Left, frame.Right - thick }) shape.Union(new Rectangle(side, frame.Top + at, thick, Math.Min(dash, frame.Height - at)));
            }
            if (labelled) shape.Union(box);
            Region old = Region;
            Region = shape;
            if (old != null) old.Dispose();
            Native.SetWindowPos(Handle, Native.TOPMOST, all.Left, all.Top, all.Width, all.Height, Native.SWP_NOACTIVATE);
            Native.SetWindowDisplayAffinity(Handle, leftOut ? Native.WDA_EXCLUDEFROMCAPTURE : Native.WDA_NONE);
            Invalidate();
            if (!Visible) Visible = true;
        }

        public void Away() { shown = ""; if (Visible) Visible = false; }

        protected override void OnPaint(PaintEventArgs e)
        {
            // A bright line with a dark edge on both sides, so it shows on a white window and on a black one.
            int rim = Math.Max(1, (int)Math.Round(scale));
            using (var dark = new SolidBrush(Ink)) e.Graphics.FillRectangle(dark, ClientRectangle);
            using (var bright = new Pen(line, thick - rim * 2) { Alignment = System.Drawing.Drawing2D.PenAlignment.Inset }) e.Graphics.DrawRectangle(bright, Rectangle.Inflate(ring, -rim, -rim));
            if (card.IsEmpty) return;
            using (var ink = new SolidBrush(Ink)) e.Graphics.FillRectangle(ink, card);
            using (var edge = new SolidBrush(line)) e.Graphics.FillRectangle(edge, new Rectangle(card.Left, card.Top, Math.Max(3, (int)(3 * scale)), card.Height));
            int pad = (int)(11 * scale), y = card.Top + (int)(9 * scale);
            using (var big = Big)
            using (var small = Small)
            {
                foreach (string text in new[] { name, about, hint })
                {
                    if (text.Length == 0) continue;
                    Font font = text == name ? big : small;
                    int high = TextRenderer.MeasureText(text, font, Size.Empty, TextFormatFlags.NoPrefix).Height;
                    TextRenderer.DrawText(e.Graphics, text, font, new Rectangle(card.Left + pad, y, card.Width - pad * 2, high), text == name ? Words : text == hint ? line : Quiet, Ink,
                        TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis | TextFormatFlags.Left);
                    y += high;
                }
            }
        }
    }

    /// <summary>An unseen sheet over every screen while you choose with a click, so the click chooses and doesn't press what's under it.</summary>
    sealed class Veil : Form
    {
        public Veil()
        {
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = false;
            AutoScaleMode = AutoScaleMode.None;
            BackColor = Color.Black;
            Opacity = 0.01;
            Cursor = Cursors.Cross;
            Text = "Click what you mean";
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        protected override CreateParams CreateParams
        {
            get { CreateParams made = base.CreateParams; made.ExStyle |= 0x8 | 0x80 | 0x08000000; return made; }
        }
    }

    /// <summary>What letting go means, kept apart from the window so it can be checked by itself.</summary>
    static class LetGo
    {
        /// <summary>
        /// Whether to ask once more and wait. Not when you're only moving Chaser, nobody's connected, it's the desktop or the taskbar, or
        /// everyone has already answered for this very spot.
        /// </summary>
        public static bool MustAsk(bool connected, bool moving, bool onWindow, bool sure, Point sureSpot, Point at)
        {
            return connected && !moving && onWindow && !(sure && sureSpot == at);
        }

        /// <summary>A late answer is never taken as "nothing there": then nobody knows, and Chaser says so.</summary>
        public static string Means(bool answered, bool found, bool late, bool rested)
        {
            return !answered ? "unsure" : found ? "target" : late ? "unsure" : rested ? "window" : "moved";
        }

        /// <summary>Whether the whole window may be offered: only once everyone connected has said there's nothing of theirs here.</summary>
        public static bool MayOfferWindow(bool connected, bool sure, Point sureSpot, Point at, double reach)
        {
            return !connected || (sure && Math.Abs(at.X - sureSpot.X) + Math.Abs(at.Y - sureSpot.Y) <= reach);
        }
    }

    sealed partial class Window
    {
        /// <summary>What's under the pointer: something a connected program named, or any other window by its name and title.</summary>
        sealed class Found { public Dictionary<string, object> Data; public Rectangle Box; public bool WholeWindow; }

        const int LookEvery = 70, LookAgain = 400, RestOnWindow = 550, HoldFor = 2000, AimFor = 45000, AskFor = 2600, SayAfter = 200, UnsureFor = 4000;  // milliseconds
        readonly Outline outline = new Outline();
        readonly System.Windows.Forms.Timer aim = new System.Windows.Forms.Timer { Interval = 30 };
        Veil veil;
        Found over;
        bool looking, seeking, asked, theirs, someoneConnected, leaveHeld;
        int look;
        long lookedAt, restedAt, aimedAt, seenAt;
        Point lookedSpot, restSpot, sureSpot, letGoAt;
        bool sure;  // everyone connected answered in time for sureSpot
        bool settling;  // let go, and asking what that was
        int unsaid;
        readonly System.Windows.Forms.Timer checking = new System.Windows.Forms.Timer { Interval = 30 };
        long settledAt;
        string aimedFrom = "panel";

        // --- What's under the pointer ---------------------------------------------------------------------

        void BeginLook()
        {
            looking = true;
            theirs = asked = sure = false;
            look++;
            unsaid++;
            outline.Away();
            restSpot = Cursor.Position;
            lookedAt = 0;
            restedAt = clock.ElapsedMilliseconds;
            if (!leaveHeld) leaveHeld = Native.RegisterHotKey(Handle, HotLeave, 0x4000, 0x1B);  // Esc, only while this lasts
        }

        /// <summary>Stop looking. Returns what was under the pointer.</summary>
        Found EndLook()
        {
            Found found = over;
            if (settling) { settling = false; checking.Stop(); } else letGoAt = Cursor.Position;
            bool tell = asked && someoneConnected;
            looking = false;
            look++;
            Leave();
            if (leaveHeld) { Native.UnregisterHotKey(Handle, HotLeave); leaveHeld = false; }
            if (tell)
            {
                Point at = letGoAt;
                Task.Factory.StartNew(delegate { try { service.Call("GET", TargetsAt(at) + "&end=1", null, 600); } catch (WebException) { } catch (IOException) { } });  // so it can drop its own highlight
            }
            return found;
        }

        const int HotLeave = 20;

        void Leave() { over = null; outline.Away(); if (carried != null && carriedOver) SayCarried(null); }

        static string TargetsAt(Point at) { return "/v1/agent/companions/targets?x=" + at.X + "&y=" + at.Y; }

        /// <summary>A few times a second while you drag or aim. It never waits: whoever answers late has nothing outlined.</summary>
        void LookUnder(Point at, bool onlyMoving)
        {
            long now = clock.ElapsedMilliseconds;
            Screen screen = Screen.FromPoint(at);
            double scale = ScaleOf(screen);
            if (onlyMoving) { Leave(); restedAt = now; return; }
            if (over != null && !over.Box.Contains(at)) Leave();
            if (Math.Abs(at.X - restSpot.X) + Math.Abs(at.Y - restSpot.Y) > 12 * scale) { restSpot = at; restedAt = now; }
            if (someoneConnected && !seeking && now - lookedAt >= LookEvery && (at != lookedSpot || now - lookedAt >= LookAgain))
            {
                seeking = asked = true;
                lookedAt = now;
                lookedSpot = at;
                int mine = look;
                Task.Factory.StartNew(delegate
                {
                    string text = null;
                    try { text = service.Call("GET", TargetsAt(at), null, 600); } catch (WebException) { } catch (IOException) { }
                    Later(delegate { seeking = false; if (looking && mine == look) Answered(text == null ? new Dictionary<string, object>() : Json.Object(text)); });
                });
            }
            if (over == null && !theirs && Rested && LetGo.MayOfferWindow(someoneConnected, sure, sureSpot, at, 12 * scale)) Outlined(WindowAt(at));
        }

        bool Rested { get { return clock.ElapsedMilliseconds - restedAt >= (aim.Enabled ? 250 : RestOnWindow); } }

        // --- Letting go -------------------------------------------------------------------------------------
        // While you move, whoever is slow is passed over. Once you've let go, a guess would have you talking about the wrong thing, so it asks
        // again and waits. If nobody can say, Chaser goes back to where it was and tells you.

        /// <summary>You let go, or clicked. `use` gets what's there, or null when there's nothing to choose. `unsure` is for when nobody could say.</summary>
        void Decide(Point at, bool moving, Action<Found> use, Action unsure)
        {
            if (settling) return;
            letGoAt = at;
            Found window = moving ? null : WindowAt(at);  // now, not after the wait: it may have changed by then
            bool rested = aim.Enabled || Rested;
            if (!LetGo.MustAsk(someoneConnected, moving, !moving && WindowUnder(at) != IntPtr.Zero, sure, sureSpot, at))
            {
                Found now = over;
                use(moving ? null : now ?? (aim.Enabled ? window : null));
                return;
            }
            settling = asked = true;
            looking = false;
            int mine = ++look;
            settledAt = clock.ElapsedMilliseconds;
            checking.Tick -= Checking;
            checking.Tick += Checking;
            checking.Start();
            Task.Factory.StartNew(delegate
            {
                string text = null;
                try { text = service.Call("GET", TargetsAt(at) + "&settle=1", null, AskFor); } catch (WebException) { } catch (IOException) { }
                Later(delegate
                {
                    if (!settling || mine != look) return;  // Esc, or something else was opened
                    var value = text == null ? new Dictionary<string, object>() : Json.Object(text);
                    Found theirs = Theirs(value, at);
                    string means = LetGo.Means(value.ContainsKey("targets"), theirs != null, Json.Flag(value, "late", true), rested);
                    if (means == "unsure") { unsure(); Unsure(at); } else use(means == "target" ? theirs : means == "window" ? window : null);
                });
            });
        }

        /// <summary>Chaser waits beside where you let go. Most answers are there before this has anything to say.</summary>
        void Checking(object sender, EventArgs e)
        {
            if (!settling) { checking.Stop(); return; }
            Screen screen = Screen.FromPoint(letGoAt);
            double scale = ScaleOf(screen);
            Carry(letGoAt, false, screen.Bounds, scale);
            if (clock.ElapsedMilliseconds - settledAt < SayAfter) return;
            if (carriedOver) SayCarried(null);  // it's no longer sure of what it last said
            SayAt(letGoAt, "Checking what that is", "Press Esc to cancel", true);
        }

        void SayAt(Point at, string words, string more, bool fine)
        {
            Screen screen = Screen.FromPoint(at);
            double scale = ScaleOf(screen);
            int half = (int)(14 * scale);
            outline.Round(new Rectangle(at.X - half, at.Y - half, half * 2, half * 2), words, more, "", false, fine, scale, screen.Bounds, place.Exclude);
        }

        void Unsure(Point at)
        {
            SayAt(at, "Couldn't tell what that was", "Try again", false);
            int mine = ++unsaid;
            var gone = new System.Windows.Forms.Timer { Interval = UnsureFor };
            gone.Tick += delegate { gone.Dispose(); if (mine == unsaid && !looking) outline.Away(); };
            gone.Start();
        }

        /// <summary>Let go while carrying it.</summary>
        void Dropped(Point at, bool moving)
        {
            Decide(at, moving, delegate(Found found)
            {
                EndLook();
                PutDown();
                if (found != null) { pointing = false; Choose(found, StandsAt()); } else Settle();  // chosen, it goes home afterwards; it wasn't moved
            }, LeaveOff);
        }

        /// <summary>The first thing a connected program named that's really under this point.</summary>
        static Found Theirs(Dictionary<string, object> value, Point at)
        {
            foreach (var row in Json.Rows(value, "targets"))
            {
                object found;
                var numbers = new List<int>();
                if (row.TryGetValue("rect", out found) && found is System.Collections.IEnumerable) foreach (object one in (System.Collections.IEnumerable)found) if (one is int) numbers.Add((int)one);
                if (numbers.Count != 4) continue;
                var box = new Rectangle(numbers[0], numbers[1], numbers[2], numbers[3]);
                if (box.Contains(at)) return new Found { Data = row, Box = box };
            }
            return null;
        }

        void Answered(Dictionary<string, object> value)
        {
            Point at = Cursor.Position;
            Found named = Theirs(value, at);
            bool late = Json.Flag(value, "late", true);
            theirs = named != null;
            if (!late) { sure = true; sureSpot = lookedSpot; }
            if (named != null) { seenAt = clock.ElapsedMilliseconds; Outlined(named); return; }
            // Late, somewhere new: the whole window was offered for another spot, so it isn't offered here until everyone has answered.
            if (over != null && over.WholeWindow && late && !LetGo.MayOfferWindow(true, sure, sureSpot, at, 12 * ScaleOf(Screen.FromPoint(at)))) { Leave(); return; }
            // A late answer isn't "nothing there": what you're still on stays outlined for a moment, or it would flicker and be missed as you let go.
            if (over != null && !over.WholeWindow && late && clock.ElapsedMilliseconds - seenAt < HoldFor) { theirs = true; return; }
            if (over != null && !over.WholeWindow) Leave();
        }

        void Outlined(Found found)
        {
            if (found == null) return;
            over = found;
            Screen screen = Screen.FromRectangle(found.Box);
            string name = Json.Text(found.Data, "label"), about, hint;
            bool can = Json.Texts(found.Data, "can").Count > 0;
            if (carried != null)
            {
                outline.Round(found.Box, "", "", "", found.WholeWindow, can, ScaleOf(screen), screen.Bounds, place.Exclude);
                SayCarried(found);
                return;
            }
            if (found.WholeWindow)
            {
                about = "Only its name and title are used";
                hint = aim.Enabled ? "Click to tell Chaser about this window" : "Let go to tell Chaser about this window";
            }
            else
            {
                var parts = new List<string>();
                foreach (string part in new[] { Json.Text(found.Data, "agent"), Json.Text(found.Data, "state"), Json.Text(found.Data, "from") }) if (part.Length > 0) parts.Add(part);
                about = string.Join(", ", parts);
                string why = Json.Text(found.Data, "why_not");
                hint = !can ? (why.Length > 0 ? why : "This can't be used") : aim.Enabled ? "Click to point Chaser at it" : "Let go to point Chaser at it";
            }
            outline.Round(found.Box, name, about, hint, found.WholeWindow, can, ScaleOf(screen), screen.Bounds, place.Exclude);
        }

        // --- Carrying it ------------------------------------------------------------------------------------
        // Picked up, Chaser shrinks to the size of a pointer and rides beside the real one, so it never covers what you're aiming at.
        // Over something it opens out just enough to say what that is and what letting go does.

        Rectangle? carried;  // where it is on the way to the pointer
        bool carriedOver, askHere;
        int askHeight = 250;

        void Lift(Point at)
        {
            Native.RECT rect;
            Native.GetWindowRect(Handle, out rect);
            carried = Rectangle.FromLTRB(rect.Left, rect.Top, rect.Right, rect.Bottom);
            carriedOver = false;
            SayCarried(null);
        }

        void SayCarried(Found found)
        {
            carriedOver = found != null;
            var told = new Dictionary<string, object> { { "type", "carry" }, { "on", true }, { "over", carriedOver } };
            if (carriedOver) { told["target"] = found.Data; told["whole"] = found.WholeWindow; }
            Send(told);
        }

        void Carry(Point at, bool moving, Rectangle screen, double scale)
        {
            if (carried == null) return;
            Rectangle now = carried.Value;
            int w = (int)((carriedOver ? 352 : 56) * scale), h = (int)(56 * scale), gap = (int)(20 * scale);
            int x = moving ? at.X - w / 2 : at.X + gap, y = moving ? at.Y - h / 2 : at.Y + gap;
            if (!moving && x + w > screen.Right) x = at.X - gap - w;
            if (!moving && y + h > screen.Bottom) y = at.Y - gap - h;
            x = Math.Max(screen.Left, Math.Min(x, screen.Right - w));
            y = Math.Max(screen.Top, Math.Min(y, screen.Bottom - h));
            // It follows a little behind, as something held does, and is there within a tenth of a second.
            now = !Native.Animates() ? new Rectangle(x, y, w, h) : new Rectangle(now.X + (int)Math.Round((x - now.X) * 0.45), now.Y + (int)Math.Round((y - now.Y) * 0.45), w, h);
            carried = now;
            Native.SetWindowPos(Handle, IntPtr.Zero, now.X, now.Y, now.Width, now.Height, Native.SWP_NOACTIVATE | 4);
        }

        void PutDown()
        {
            carried = null;
            carriedOver = false;
            drawnFor = "";  // it was only the face, so the shape it goes back to is drawn again
            Send(new Dictionary<string, object> { { "type", "carry" }, { "on", false } });
        }

        /// <summary>The window under a point, by name and title. Never one that's private, or that holds keys and passwords.</summary>
        Found WindowAt(Point at)
        {
            IntPtr window = WindowUnder(at);
            if (window == IntPtr.Zero) return null;
            var info = FrontWindow(window);
            string app = Json.Text(info, "app"), title = Json.Text(info, "title");
            if (app.Length == 0 || Private(app, title)) return null;
            Native.RECT rect;
            if (Native.DwmGetWindowAttribute(window, 9, out rect, 16) != 0) Native.GetWindowRect(window, out rect);  // without the unseen border
            string known = app.Length > 1 ? char.ToUpperInvariant(app[0]) + app.Substring(1) : app;
            return new Found
            {
                WholeWindow = true, Box = Rectangle.FromLTRB(rect.Left, rect.Top, rect.Right, rect.Bottom),
                Data = new Dictionary<string, object> { { "source", "" }, { "from", known }, { "id", "" }, { "kind", "window" }, { "label", title.Length > 0 ? title : known }, { "app", app }, { "title", title },
                    { "can", new[] { "context" } }, { "agent", "" }, { "state", "" }, { "why_not", "" } }
            };
        }

        static readonly string[] PrivateWords = { "inprivate", "incognito", "private browsing", "private window", "wallet", "metamask", "password", "credential", "sign in to windows" };
        static readonly string[] PrivateApps = { "1password", "bitwarden", "keepass", "keepassxc", "dashlane", "lastpass", "credentialuibroker", "consent", "lockapp", "logonui" };

        static bool Private(string app, string title)
        {
            string name = app.ToLowerInvariant(), words = title.ToLowerInvariant();
            if (Array.IndexOf(PrivateApps, name) >= 0) return true;
            foreach (string word in PrivateWords) if (words.Contains(word)) return true;
            return false;
        }

        /// <summary>The topmost ordinary window under a point, looking through Chaser's own.</summary>
        static IntPtr WindowUnder(Point at)
        {
            uint own = (uint)System.Diagnostics.Process.GetCurrentProcess().Id;
            IntPtr found = IntPtr.Zero;
            Native.EnumWindows(delegate(IntPtr hwnd, IntPtr _)
            {
                uint pid;
                Native.GetWindowThreadProcessId(hwnd, out pid);
                if (pid == own || !Native.IsWindowVisible(hwnd) || Native.IsIconic(hwnd)) return true;
                int cloaked;
                if (Native.DwmGetWindowAttribute(hwnd, 14, out cloaked, 4) == 0 && cloaked != 0) return true;  // on another desktop, or asleep
                Native.RECT r;
                if (!Native.GetWindowRect(hwnd, out r) || at.X < r.Left || at.X >= r.Right || at.Y < r.Top || at.Y >= r.Bottom) return true;
                if ((Native.GetWindowLongPtr(hwnd, Native.GWL_EXSTYLE).ToInt64() & 0x20) != 0) return true;  // clicks go through it
                var kind = new StringBuilder(64);
                Native.GetClassName(hwnd, kind, kind.Capacity);
                string name = kind.ToString();
                if (name == "Progman" || name == "WorkerW" || name == "Shell_TrayWnd" || name == "Shell_SecondaryTrayWnd" || name == "XamlExplorerHostIslandWindow") return false;  // the desktop or the taskbar is what's there
                var title = new StringBuilder(128);
                if (Native.GetWindowText(hwnd, title, title.Capacity) <= 0 || r.Right - r.Left < 80 || r.Bottom - r.Top < 60) return true;
                found = hwnd;
                return false;
            }, IntPtr.Zero);
            return found;
        }

        // --- Choosing it -----------------------------------------------------------------------------------

        /// <summary>
        /// You let go on it, or clicked it. Chaser opens where you say what you want done, and nothing is sent until you send it.
        /// If the panel was open, that's where it goes.
        /// </summary>
        void Choose(Found found, string from)
        {
            if (Json.Texts(found.Data, "can").Count == 0) { Arrange(); return; }
            IntPtr front = Native.GetForegroundWindow();
            beforeSummon = from;
            before = front == Handle ? IntPtr.Zero : front;
            peekedFrom = null;
            DropStrip();
            askHere = IsSmall(from) || from == "bar";
            askBox = found.Box;
            askSpot = letGoAt;
            SetLevel(askHere ? "ask" : "panel", false);
            Reveal(true);
            Send(new Dictionary<string, object> { { "type", "target" }, { "target", found.Data } });
            Send(new Dictionary<string, object> { { "type", "focus" } });
        }

        Rectangle askBox;
        Point askSpot;

        /// <summary>Next to what you let go on, so you can still see it: under it, over it, or to one side. Failing all that, where Chaser lives.</summary>
        Point BesideIt(int w, int h, int gap, int homeX, int homeY)
        {
            Rectangle area = Screen.FromPoint(askSpot).WorkingArea;
            int x = Math.Max(area.Left + gap, Math.Min(askSpot.X - w / 2, area.Right - gap - w)), y = Math.Max(area.Top + gap, Math.Min(askSpot.Y - h / 2, area.Bottom - gap - h));
            if (askBox.Bottom + gap + h <= area.Bottom) return new Point(x, Math.Max(area.Top, askBox.Bottom + gap));
            if (askBox.Top - gap - h >= area.Top) return new Point(x, askBox.Top - gap - h);
            if (askBox.Right + gap + w <= area.Right) return new Point(askBox.Right + gap, y);
            if (askBox.Left - gap - w >= area.Left) return new Point(askBox.Left - gap - w, y);
            return new Point(homeX, homeY);
        }

        /// <summary>Sent or cancelled: back to the size it was, and the keyboard back to the app you were in.</summary>
        void LeaveAsk()
        {
            if (level != "ask") return;
            if (before != IntPtr.Zero) Native.SetForegroundWindow(before);
            SetLevel(beforeSummon, false);
        }

        /// <summary>"Click it on the screen": Chaser gets out of the way, and the next click chooses.</summary>
        void StartAim()
        {
            if (aim.Enabled || Held) return;
            aimedFrom = level == "full" ? "panel" : level == "ask" ? beforeSummon : StandsAt();
            if (stripFrom != null) DropStrip();
            peekedFrom = null;
            aimedAt = clock.ElapsedMilliseconds;
            if (veil == null)
            {
                veil = new Veil();
                veil.MouseDown += delegate(object sender, MouseEventArgs e) { if (e.Button == MouseButtons.Left) Decide(Cursor.Position, false, Aimed, delegate { StopAim(true); }); else StopAim(true); };
                aim.Tick += delegate { if (settling) return; if (clock.ElapsedMilliseconds - aimedAt > AimFor) StopAim(true); else LookUnder(Cursor.Position, false); };
            }
            SetLevel("strip", false);
            Send(new Dictionary<string, object> { { "type", "pointing" }, { "on", true } });
            BeginLook();
            Rectangle all = SystemInformation.VirtualScreen;
            veil.Visible = true;
            Native.SetWindowPos(veil.Handle, Native.TOPMOST, all.Left, all.Top, all.Width, all.Height, Native.SWP_NOACTIVATE);
            aim.Start();
        }

        void Aimed(Found found)
        {
            if (found == null || Json.Texts(found.Data, "can").Count == 0)  // nothing here to choose, so keep aiming
            {
                if (settling) { settling = false; checking.Stop(); looking = true; lookedAt = 0; Leave(); }
                return;
            }
            StopAim(false);
            Choose(found, aimedFrom);
        }

        void StopAim(bool goBack)
        {
            if (!aim.Enabled) return;
            aim.Stop();
            EndLook();
            veil.Visible = false;
            Send(new Dictionary<string, object> { { "type", "pointing" }, { "on", false } });
            SetLevel(aimedFrom, false);
            if (goBack && !IsSmall(aimedFrom)) Reveal(true);
        }

        /// <summary>Esc while dragging or aiming: nothing chosen, and the window goes back to where it was.</summary>
        void LeaveOff()
        {
            if (aim.Enabled) { StopAim(true); return; }
            if (!Held) return;
            drag.Stop();
            EndLook();
            if (pointing) { pointing = false; PutDown(); }
            Arrange();
        }
    }
}
