// The talk keys, and the words that show while you're still talking.
//
// Kept apart from the window so both can be tried without one. Written for the C# 5 compiler inside Windows.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Speech.Recognition;
using System.Threading;

namespace Chaser.Overlay
{
    /// <summary>
    /// Talk keys made only of Ctrl, Alt, Shift and the Windows key. Windows has no shortcut for those, so the window looks at
    /// which of them are down. Another key pressed with them means you wanted that app's or Windows' own shortcut, so talking gives way.
    /// </summary>
    public sealed class HeldKeys
    {
        const int Settle = 120;  // milliseconds. Long enough to tell holding the keys from Ctrl+Win+Left
        int stage;  // 0 waiting, 1 just pressed, 2 talking, 3 given way until every key is up
        long since;

        /// <summary>
        /// What to do now: "down", "up" or "cancel", each with the moment it happened. "near" comes first, the moment they're all down,
        /// so you see them answer before anything opens. "far" means it came to nothing.
        /// </summary>
        public List<KeyValuePair<string, long>> Look(bool all, bool any, bool other, long at)
        {
            var told = new List<KeyValuePair<string, long>>();
            if (stage == 0) { if (all && !other) { stage = 1; since = at; told.Add(new KeyValuePair<string, long>("near", at)); } else if (other && any) stage = 3; }
            else if (stage == 1)
            {
                if (other) { told.Add(new KeyValuePair<string, long>("far", at)); stage = 3; }
                else if (!all) { told.Add(new KeyValuePair<string, long>("down", since)); told.Add(new KeyValuePair<string, long>("up", at)); stage = 0; }  // a tap
                else if (at - since >= Settle) { told.Add(new KeyValuePair<string, long>("down", since)); stage = 2; }
            }
            else if (stage == 2)
            {
                if (other) { told.Add(new KeyValuePair<string, long>("cancel", at)); stage = 3; }
                else if (!all) { told.Add(new KeyValuePair<string, long>("up", at)); stage = 0; }
            }
            else if (!any && !other) stage = 0;
            return told;
        }
    }

    /// <summary>
    /// The words as you say them, from the speech recogniser inside Windows. Nothing leaves this computer and nothing is kept.
    /// They're a first guess to show you're being heard. The words Chaser uses are worked out from the whole recording when you let go.
    /// </summary>
    public sealed class LiveWords
    {
        readonly object gate = new object();
        readonly Action<string, string> said;  // what it's sure of, and what it's still guessing
        SpeechRecognitionEngine engine;
        string sure = "";
        bool on, running, broken;

        public LiveWords(Action<string, string> said) { this.said = said; }

        /// <summary>Loading the words takes a second or two, so it's done before you first talk. It opens no microphone.</summary>
        public void Warm() { ThreadPool.QueueUserWorkItem(delegate { lock (gate) Load(); }); }

        void Load()
        {
            if (engine != null || broken) return;
            try
            {
                RecognizerInfo best = null;
                foreach (RecognizerInfo one in SpeechRecognitionEngine.InstalledRecognizers())
                    if (best == null || one.Culture.Equals(CultureInfo.CurrentUICulture)) best = one;
                if (best == null) { broken = true; return; }
                var made = new SpeechRecognitionEngine(best);
                made.LoadGrammar(new DictationGrammar());
                made.SpeechHypothesized += delegate(object _, SpeechHypothesizedEventArgs e) { if (on) said(sure, e.Result.Text); };
                made.SpeechRecognized += delegate(object _, SpeechRecognizedEventArgs e) { if (on) { sure = (sure + " " + e.Result.Text).Trim(); said(sure, ""); } };
                made.RecognizeCompleted += delegate { running = false; };
                engine = made;
            }
            catch (Exception) { broken = true; }  // no recogniser for this language: the words come when you let go instead
        }

        public void Start(string file = null)
        {
            on = true;
            ThreadPool.QueueUserWorkItem(delegate
            {
                lock (gate)
                {
                    Load();
                    if (engine == null || !on) return;
                    for (int tries = 0; running && tries < 40; tries++) Thread.Sleep(25);  // the last one is still closing
                    if (running || !on) return;
                    try
                    {
                        sure = "";
                        if (file == null) engine.SetInputToDefaultAudioDevice(); else engine.SetInputToWaveFile(file);
                        running = true;
                        engine.RecognizeAsync(RecognizeMode.Multiple);
                    }
                    catch (Exception) { running = false; }  // no microphone Windows calls the usual one
                }
            });
        }

        public void Stop()
        {
            if (!on) return;
            on = false;
            ThreadPool.QueueUserWorkItem(delegate
            {
                lock (gate)
                {
                    if (engine == null || on) return;
                    try
                    {
                        engine.RecognizeAsyncCancel();
                        for (int tries = 0; running && tries < 80; tries++) Thread.Sleep(25);
                        if (!running) engine.SetInputToNull();  // lets go of the microphone
                    }
                    catch (Exception) { }
                }
            });
        }
    }
}
