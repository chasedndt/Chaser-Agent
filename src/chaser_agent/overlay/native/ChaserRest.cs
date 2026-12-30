// Resting: nothing on screen but the icon by the clock, and the slim strip that comes back for a moment when there's something to say.
//
// The strip never takes the keyboard from the app you're in. While you're busy (full screen, presenting, sharing your screen, or in
// do not disturb) it waits, and says it once afterwards. Written for the C# 5 compiler inside Windows.

using System;
using System.Collections.Generic;
using System.Drawing;
using System.Windows.Forms;

namespace Chaser.Overlay
{
    sealed partial class Window
    {
        /// <summary>One thing worth coming back for. `Key` is the need it's about, so it goes when that need is answered.</summary>
        sealed class Word { public string State, Who, Words, Line, Session, Key, Id = "", Link = ""; public List<string> Can = new List<string>(); }

        readonly System.Windows.Forms.Timer strip = new System.Windows.Forms.Timer { Interval = 250 };
        readonly List<Word> showing = new List<Word>(), waitingWords = new List<Word>();
        string stripFrom;  // the size to go back to; nothing while the strip isn't up
        bool stripHidden, talking;
        long stripUntil;

        static int Rank(string state) { return state == "needs" ? 0 : state == "failed" || state == "not_delivered" || state == "unknown" ? 1 : 2; }
        static int StaysFor(string state) { return state == "needs" ? 30000 : state == "failed" || state == "not_delivered" || state == "queued" || state == "unknown" ? 20000 : state == "note" ? 14000 : 8000; }

        /// <summary>From the smallest size, news slides out beside the face at the face's own height.</summary>
        bool Slim { get { return stripFrom == "mini" && showing.Count > 0 && showing[0].Can.Count == 0 && showing[0].Words.Length + showing[0].Line.Length <= (place.Corner[1] == 'r' ? 27 : 31); } }  // words that wouldn't fit get the taller strip, not a cut-off end
        bool sentSlim;
        int stripHeight = 60;  // taller for words that need more than a line. The page measures them

        /// <summary>The size it's really at, leaving out a strip or a bar that's only here for a moment.</summary>
        string StandsAt()
        {
            string at = peekedFrom ?? level;
            return at == "strip" ? stripFrom ?? place.Small : at;
        }

        /// <summary>A moment to stay out of the way.</summary>
        bool Busy()
        {
            int state;
            bool windows = (Native.SHQueryUserNotificationState(out state) == 0 && state != 5 && state != 7) || Moment.DoNotDisturb();  // locked, full screen, a game, presenting, or do not disturb
            return (windows && !options.IgnoreQuiet) || FullScreenHere() || Moment.Sharing();
        }

        /// <summary>What it may come up for is chosen in Settings. The mark on Chaser and the count by the clock show either way.</summary>
        bool Wanted(Word word)
        {
            return word.State == "needs" ? place.Needs : word.State == "note" ? place.Reminders : place.Ends;
        }

        /// <summary>One of the switches in Settings. They only change what comes up, and whether a picture of the screen shows Chaser.</summary>
        void Choice(string what, bool on)
        {
            if (what == "capture") { excludeItem.Checked = !on; return; }
            if (what == "needs") place.Needs = on; else if (what == "ends") place.Ends = on; else if (what == "reminders") place.Reminders = on; else return;
            waitingWords.RemoveAll(delegate(Word word) { return !Wanted(word); });
            place.Save();
            SendChoices();
        }

        void SendChoices() { Send(new Dictionary<string, object> { { "type", "choices" }, { "needs", place.Needs }, { "ends", place.Ends }, { "reminders", place.Reminders }, { "capture", !place.Exclude } }); }

        /// <summary>Something happened while Chaser was small, resting or hidden.</summary>
        void Say(List<Word> words)
        {
            words = words.FindAll(Wanted);
            if (words.Count == 0) return;
            if (Busy() || talking || Held || aim.Enabled || (peekedFrom != null && peekedFrom != "strip")) { waitingWords.AddRange(words); return; }
            foreach (Word word in words) showing.RemoveAll(delegate(Word old) { return old.Key == word.Key; });
            showing.AddRange(words);
            showing.Sort(delegate(Word a, Word b) { return Rank(a.State).CompareTo(Rank(b.State)); });
            StripUp(StaysFor(showing[0].State));
            ShowWords();
        }

        /// <summary>You pressed Chaser while it was small: the few things worth having to hand, for a moment.</summary>
        void Handy()
        {
            if (!IsSmall(level) || level == "rest") return;
            showing.Clear();
            StripUp(7000);
            Send(new Dictionary<string, object> { { "type", "strip" }, { "state", "handy" } });
        }

        /// <summary>What became of the words you sent, from the page that sent them. It's only ever shown.</summary>
        void Sent(Dictionary<string, object> message)
        {
            string state = Json.Text(message, "state");
            if (Array.IndexOf(new[] { "delivered", "queued", "needs_approval", "not_delivered", "unknown" }, state) < 0 || !(IsSmall(level) || level == "strip")) return;
            string key = "sent";
            showing.RemoveAll(delegate(Word old) { return old.Key == key; });
            showing.Insert(0, new Word { State = state == "needs_approval" ? "needs" : state, Who = Json.Text(message, "who"), Words = Json.Text(message, "words"), Line = Json.Text(message, "line"), Session = "", Key = key, Link = Json.Text(message, "link") });
            StripUp(StaysFor(showing[0].State));
            ShowWords();
        }

        /// <summary>You answered this one from the strip, so it makes way for the next.</summary>
        void Said(string key)
        {
            if (showing.RemoveAll(delegate(Word word) { return word.Key == key; }) == 0) return;
            if (showing.Count > 0) ShowWords(); else if (!talking) StripDown();
        }

        // --- What Chaser is keeping in mind for you: reminders, and news about what it watches -----------------------

        DateTime nextNotices = DateTime.MinValue;
        readonly HashSet<string> noticed = new HashSet<string>();
        bool askingNotices;

        /// <summary>Every half minute, so a reminder is on time. An older service has none, so it isn't asked again for a good while.</summary>
        void PollNotices()
        {
            if (askingNotices || !pageReady || DateTime.UtcNow < nextNotices) return;
            askingNotices = true;
            nextNotices = DateTime.UtcNow.AddSeconds(30);
            System.Threading.Tasks.Task.Factory.StartNew(delegate
            {
                string text = null;
                bool none = false;
                try { text = service.Call("GET", "/v1/agent/watch/notices", null); }
                catch (System.Net.WebException error) { var reply = error.Response as System.Net.HttpWebResponse; none = reply != null && reply.StatusCode == System.Net.HttpStatusCode.NotFound; }
                catch (System.IO.IOException) { }
                Later(delegate
                {
                    askingNotices = false;
                    if (none) nextNotices = DateTime.UtcNow.AddMinutes(30);
                    if (text != null) Noticed(Json.Object(text));
                });
            });
        }

        static readonly string[] Answers = { "done", "later", "watch", "stop" };

        void Noticed(Dictionary<string, object> value)
        {
            var here = new HashSet<string>();
            var words = new List<Word>();
            foreach (var row in Json.Rows(value, "notices"))
            {
                string id = Json.Text(row, "id"), tone = Json.Text(row, "tone");
                if (id.Length == 0) continue;
                here.Add("watch:" + id);
                if (!noticed.Add(id)) continue;
                var can = new List<string>();
                foreach (string one in Answers) if (Json.Texts(row, "can").Contains(one)) can.Add(one);
                string title = tone == "reminder" ? "Reminder" : tone == "progress" ? "Progress" : tone == "finished" ? "Finished" : tone == "failed" ? "Failed" : tone == "needs_you" ? "Needs you" : "Idea";
                words.Add(new Word { State = tone == "needs_you" ? "needs" : tone == "failed" || tone == "finished" ? tone : "note", Who = "Chaser", Words = title, Line = Json.Text(row, "words"), Session = "", Key = "watch:" + id, Id = id, Can = can, Link = Json.Text(row, "link") });
            }
            Send(new Dictionary<string, object> { { "type", "notices" }, { "count", here.Count } });
            Predicate<Word> over = delegate(Word word) { return word.Key.StartsWith("watch:", StringComparison.Ordinal) && !here.Contains(word.Key); };  // answered somewhere else
            waitingWords.RemoveAll(over);
            if (showing.RemoveAll(over) > 0) { if (showing.Count > 0) ShowWords(); else if (!talking) StripDown(); }
            if (words.Count > 0 && (!Visible || IsSmall(level) || level == "strip" || stripFrom != null)) Say(words);
        }

        void ShowWords()
        {
            if (showing.Count == 0) return;
            Word word = showing[0];
            Send(new Dictionary<string, object> { { "type", "strip" }, { "state", word.State }, { "who", word.Who }, { "words", word.Words }, { "line", word.Line }, { "session", word.Session }, { "more", showing.Count - 1 }, { "key", word.Key }, { "id", word.Id }, { "can", word.Can }, { "link", word.Link } });
            if (level == "strip" && sentSlim != Slim) { Arrange(); SendLevel(); }  // this one needs more room than the last, or less
        }

        void StripUp(int milliseconds)
        {
            if (stripFrom == null)
            {
                stripFrom = StandsAt();
                stripHidden = !Visible && stripFrom != "rest";
                SetLevel("strip", false);
                Show(false);
                strip.Start();
            }
            stripUntil = Math.Max(stripUntil, clock.ElapsedMilliseconds + milliseconds);
        }

        void StripDown()
        {
            string back = stripFrom;
            bool hide = stripHidden;
            DropStrip();
            if (back == null) return;
            if (peekedFrom == "strip") { peekedFrom = back; return; }  // it's a bar at the moment, and goes back from there
            if (level != "strip") return;
            if (hide) { hiddenByPerson = true; Conceal(false); }
            SetLevel(back, false);
        }

        /// <summary>The strip is over, because something else was opened or it has had its time.</summary>
        void DropStrip()
        {
            strip.Stop();
            stripFrom = null;
            stripHidden = false;
            stripUntil = 0;
            stripHeight = 60;
            showing.Clear();
            Send(new Dictionary<string, object> { { "type", "strip" }, { "state", "" } });
        }

        void StripTick()
        {
            if (stripFrom == null) { strip.Stop(); return; }
            long now = clock.ElapsedMilliseconds;
            if (talking || peekedFrom != null || Held || (Visible && DesktopBounds.Contains(Cursor.Position))) stripUntil = Math.Max(stripUntil, now + 2500);  // you're reading it, or using it
            else if (now >= stripUntil) StripDown();
        }

        /// <summary>Every second and a half: say what waited once there's a better moment, and leave when there's a worse one.</summary>
        void Settled()
        {
            if (waitingWords.Count == 0 && (stripFrom == null || talking || showing.Count == 0)) return;
            if (Busy())
            {
                if (stripFrom == null || talking || showing.Count == 0) return;
                waitingWords.InsertRange(0, showing);
                StripDown();
                return;
            }
            if (waitingWords.Count == 0 || !pageReady || talking || Held || aim.Enabled || (peekedFrom != null && peekedFrom != "strip")) return;
            var words = new List<Word>(waitingWords);
            waitingWords.Clear();
            if (Visible && StandsAt() != "rest" && !IsSmall(StandsAt())) return;  // it's open, so you can already see it
            if (words.Count > 1)
            {
                int needs = 0, failed = 0, unsure = 0, done = 0, notes = 0;
                foreach (Word word in words) if (word.State == "needs") needs++; else if (word.State == "failed") failed++; else if (word.State == "unknown") unsure++; else if (word.State == "note") notes++; else done++;
                var parts = new List<string>();
                if (needs > 0) parts.Add(needs == 1 ? "1 needs you" : needs + " need you");
                if (failed > 0) parts.Add(failed + " failed");
                if (unsure > 0) parts.Add(unsure + " not sure");
                if (done > 0) parts.Add(done + " finished");
                if (notes > 0) parts.Add(notes == 1 ? "1 reminder" : notes + " reminders");
                words = new List<Word> { new Word { State = needs > 0 ? "needs" : failed > 0 ? "failed" : unsure > 0 ? "unknown" : done > 0 ? "finished" : "note", Who = "", Words = "While you were busy", Line = string.Join(", ", parts), Session = "", Key = "summary" } };
            }
            Say(words);
        }

        /// <summary>Forget anything you've since answered, whether it's on screen or still waiting to be said.</summary>
        void Answered(HashSet<string> needs)
        {
            Predicate<Word> over = delegate(Word word) { return word.State == "needs" && word.Key != "summary" && word.Key != "sent" && !word.Key.StartsWith("watch:", StringComparison.Ordinal) && !needs.Contains(word.Key); };
            waitingWords.RemoveAll(over);
            if (showing.RemoveAll(over) == 0) return;
            if (showing.Count > 0) ShowWords(); else if (!talking) StripDown();
        }

        /// <summary>Put it on screen without taking the keyboard.</summary>
        void Show(bool activate)
        {
            if (!Visible)
            {
                if (pageReady && level != "rest") Cover(Math.Max(1, ClientSize.Width), Math.Max(1, ClientSize.Height));  // it still shows what it did when it was hidden
                drawnFor = "";
                Visible = true;
                view.Visible = true;
                if (view.CoreWebView2 != null) try { view.CoreWebView2.Resume(); } catch (Exception) { }
            }
            Arrange();
            if (activate) { Native.SetForegroundWindow(Handle); Activate(); view.Focus(); }
        }
    }
}
