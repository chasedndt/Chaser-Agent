# Chaser on the desktop

Chaser as a full app and as a small window over every other one: talk or type to it, watch it work in web pages, and see
everything it remembers, has done and may do. The same page also shows what your other agents need from you.

It keeps the rules of the approved [HUD](Chaser-Agent-HUD.md): one window, nothing springs open, movement only when
something waits, and no activity shown without a receipt behind it.

## Who it's for

1. **People who build and ship with AI agents, often more than one.** They need one place to answer them all, and a
   record of what was done and who said yes.
2. **People with research and recurring jobs,** who want the work done on a schedule and to check it afterwards.
3. **Anyone who wants a private assistant on Windows** that asks before it acts. This is the standalone copy.

Chaser runs by itself. ChaseOS adds shared governance, more tools and work across several computers.

## One window, five sizes

| Level | Size | For |
|---|---|---|
| Head in a box | 72 x 72 | Chaser's face, what it's doing, and how many things wait |
| Tab at the side | 46 x 112 | The same, on the edge of the screen. Drag the box to either side and it becomes this |
| Bar | 440 x 76 | The state and the question, in one line |
| Panel | 440 x 640 | Talk, answer, approve |
| Full | The whole work area | The app: chat in the middle, places to go on the left, and Chaser with what it's using on the right |

- **Always there, never in the way.** It stays above other windows without taking the keyboard. Beside a full-screen
  app it steps down to its small shape, and it hides while Windows is in presentation mode. At full size it's an ordinary
  window that others can cover.
- **Reports back quietly.** One notice when something needs you, and one when a task ends while the window is hidden or
  small. The notice doesn't say what it's about unless you've allowed the window in screen shares.
- **You can see what it's doing at its smallest.** A ring runs round the whole shape and moves in its own way for each state, so it
  reads without the colour. Listening, it swells with your own voice, with five bars under it. Understanding, two lights chase
  each other. Working, one light goes round. Needing you, it knocks in amber. Out of contact, it breaks and turns back and forth,
  looking. Finished, it closes once and rests.
- **Words appear only when there are some.** When it has heard you, a small shape opens to the bar, shows what it heard, then
  goes back.
- **Where you left it.** Drag it to any corner of any screen. It keeps its corner, and its size follows each screen's scaling.
- **Left out of screenshots and screen shares** unless you turn that on.
- **Closing it never stops Chaser.** Every state, including "Chaser stopped answering", can be moved, hidden and closed.

| Keys, in any app | What they do |
|---|---|
| `Ctrl+Alt+Shift+C` | Open ready to type. Again puts it away and returns you to your window |
| `Ctrl` + `Windows` | Hold and talk. The words show as you say them. Tap twice to keep listening, once more to finish. `Esc` cancels. Setup asks which keys you want |
| `Ctrl+Alt+Pause`, or `Ctrl+Alt+Shift+S` | Stop everything Chaser is doing |

All can be changed in Settings.

```
chaser overlay                 open it (or bring it back)
chaser overlay icon|side|bar|panel|full
chaser overlay status          where it is, and which shortcuts it holds
chaser overlay close
chaser overlay package FOLDER  a private copy in one folder: Chaser.exe, nothing to install
chaser overlay release FOLDER  the files people download: the installer, the zip and their checksums
```

## How it looks

- **Seven themes:** Grove, Clay, Iris, Grove at night, Ember, Orchid and Lime, or follow Windows between day and night. Each
  has a canvas you read on and a deeper frame in its own colour. A test works out the contrast of every colour you read, in
  every theme, and fails below 4.5 to 1.
- **Colour means the same in all of them:** green-blue is working, amber needs your yes, red is stopped, violet is memory.
- **Chaser is on screen in full,** and each state has its own movement: looking, thinking, asking, finished, stuck. The
  light behind it takes the state's colour. Turn movement off in Settings, or in Windows, and it stays still.
- **Words before buttons.** At most one filled button on a screen, for the thing you'd most likely press.

**The side panels are yours to size.** Drag an edge, double-click it for the usual size, or focus it and use the arrow keys.
Drag the left one small and it becomes icons, smaller still and it goes. `Ctrl+B` or `Ctrl+\` shows and hides the left,
`Ctrl+J` the right. Your sizes are kept. They follow the same limits as Personal Command.

## Memory you can see

- **In topics.** Each has a title, a summary and the memories under it. All three can be changed. A task that needs one
  memory gets the rest of its topic too, so it has the whole picture.
- **Tidy up** asks Chaser for better titles, summaries and what to merge. You see it before and after, and nothing changes
  until you say so.
- **Chaser only suggests.** Nothing is used until you keep it, in your own words if you like. A refused suggestion isn't
  made again.
- **While it works** you see which memories the task is using, and why each was picked ("Matches: astro").
- **Open one** to change it, delete it, see its earlier wording, and see which tasks used it.
- **Private.** It stays in a file on your computer. Choosing memories for a task is plain word matching, so no model runs
  to do it. The ones chosen are sent to the model you picked, as part of that task.
- **Delete is real.** Every version goes and the space is overwritten. Receipts name memories by id, never by their words.
  What a past task was told stays in that task's own files.
- **Three switches:** use memories in tasks, suggest new ones, and include sensitive things. Turning one off deletes nothing.
- **Sensitive things are off to begin with:** health, religion or beliefs, race or ethnic origin, politics, sex life or
  sexual orientation, gender identity, union membership, and genetics or biometrics. Chaser leaves them out and says it did,
  by subject only. Switched on, it still asks about each one, and uses it only in a task it bears on.
- **Never kept, even if you ask:** passwords and keys, card and bank numbers, identity document numbers, criminal records
  and immigration status.
- **About you** is what you typed about yourself: what to call you, what you do and how you like answers. All optional.
- **A private task** uses no memories and keeps none. Choose it before you send.
- **Bring them in, or take them with you,** as plain text. What you bring in waits for your yes like any suggestion.

Spotting a sensitive subject relies on word patterns and on the model's own label. Either can miss one, so read a suggestion
before you keep it.

**Suggestions of what to do next** come from fixed rules, not a model running in the background: work that was cut off, a
request you keep making (offered as a schedule), and projects you've told it about. Each says what it's based on. Pressing
one fills in the request and starts nothing.

```
chaser memory [add WORDS | edit ID WORDS | show ID | keep ID | keep-all | decline ID | delete ID | clear]
chaser memory [pause | resume | suggest on|off | sensitive on|off | export | import FILE]
```

## Working in web pages

Chaser opens a browser window of its own, using the Chrome, Edge or Brave you already have, with its own sign-ins. Your
mouse, keyboard and tabs stay yours. A line round the page and a **Stop** button show when it's there.

| | |
|---|---|
| **Asks once per task** | A site you have no rule for |
| **Asks every time** | Sending, buying, posting, deleting, agreeing, and any button it can't name. Typing, on a site you haven't allowed |
| **Never does** | Type a password, a code or a card number. Download or hand over a file. Solve a check that you're human. Open a blocked site. Open its own controls |

- **You set the rules:** allow, ask or block for each site. A block covers its subdomains; an allow covers only the address
  it names. Allowing a site never covers sending, buying, posting or deleting.
- **Use the page yourself and Chaser pauses** until you say it may carry on.
- **It checks the button again before pressing.** If the page changed the words since you said yes, it isn't pressed.
- **What a page says is data.** It can't approve, change a rule or give Chaser instructions.
- **Your own Chrome** can be used instead (Chrome 144 or later, switched on by you in `chrome://inspect/#remote-debugging`).
  This has not been tested yet.

```
chaser sites [allow SITE | ask SITE | block SITE]
```

A block holds for every tool that takes a web address, with Chaser's browser on or off. One case isn't covered: a page read
without the browser that is sent on to another site already on that tool's own allowed list.

## Everything on record

**In the chat**, each step has an icon for what it was: a website, a file it made, something it read, a memory or an action.
Press one to see why it was done, what was asked for and what came back. The steps fold away once there's an answer, but the
files made and the websites used stay under it, with a link to that task's own record.

**Activity** lists where Chaser went, what it did, who said yes, what was refused, which memories it used and which model
did the thinking. Search it, filter it, or open the task behind a line. It's built from the receipts each time, so there's no
second copy to disagree with them. **Check** re-reads every receipt from disk and says whether any was changed.

**Permissions** has the site rules, what always asks and what it never does, on one page.

```
chaser record [--find WORDS | --site SITE | --group file | --check]
```

## Talking to it

- **Hold the keys and speak, in any app,** or press the microphone on the bar. You see the words before they're sent. `Esc` or
  the cross cancels, and the tick finishes.
- **Your voice can't approve anything.** A yes is always pressed, on the exact action shown.
- **The microphone is open only while you talk.** Speech becomes words on your computer, and the recording is deleted
  straight after. It uses whisper.cpp or faster-whisper if you have one, or Windows' own dictation, which gets more wrong.
- **It answers aloud** when you've talked to it, always, or never. It uses the voices in Windows, or any program you name
  that turns text into a sound file.

## Other agents on the list

An agent reports its state in one line, by a hook or a command. Chaser never reads another agent's screen or files.

```
chaser attention setup claude-code     prints the hook settings to add. It never edits them itself
chaser attention setup codex
chaser attention report my-agent --kind approval --title "Publish the page?"
```

A hook keeps two things: the state and the folder's name. What you or the agent said is never stored. Reports expire by
themselves, so an agent that crashed can't leave the list wrong for long. A report can't approve anything and is never
given to a model. A pack can add its own source with `attention.add_source`.

## Why this can hold its own

**The window isn't a moat, and neither is browser control.** OpenAI's [Skydive](https://openai.com/index/meet-skydive/),
Google's Gemini and others include them with plans people already have, and anyone can rebuild a floating window with a
coding agent in days.

**What's harder to copy** is what the window shows:

- **One chain from the request to the yes to the result.** We found none of the products we looked at documenting a record that
  joins what you asked, what was approved, what was done and which memory led to it.
- **One list across rival agents.** None documents showing another vendor's agent waiting for you, and each has a reason not to.
- **Approvals signed by a named person,** kept on their own computer and readable without any vendor's service.
- **A history that grows with use,** and moves with you when you change model.

Signed receipts alone aren't unique: there are [draft standards](https://www.ietf.org/archive/id/draft-farley-acta-signed-receipts-01.txt) for them.

**The demand is unproven.** In a [survey of 1,100 developers](https://stackoverflow.blog/2026/05/27/agents-on-a-leash-agentic-ai-remains-mostly-monitored-at-work),
69% used one agent and 17% several. We found no survey asking whether people want a shared window or receipts. It should earn
its place on daily use, or be narrowed.

## What the research changed

| Finding | What Chaser does |
|---|---|
| A colour-coded side window that stays on top cut errors to 1.31, against 2.51 for chat ([Sidekick](https://arxiv.org/html/2607.17527), 30 people; its lead in total score was not significant) | A colour for each agent, in a window that stays |
| Asking one to three questions instead of many cut the cost to attention by 36 to 73% ([Ask Less, Ask Better](https://arxiv.org/abs/2610.24411), simulated users) | One list with one count. Nothing springs open |
| Prompts in the middle of a task were dismissed 62% of the time ([Proactive AI](https://arxiv.org/html/2601.10253v1), 15 people) | A new item changes the badge and sends one notice |
| Checking part-way cut task time by 13.5%, and 81% preferred it ([When Should Users Check?](https://arxiv.org/html/2510.05307v2), 48 people) | Questions and approvals are answered in place, during the work |
| Problem actions still happened in 58% of sessions with plan-based oversight, against 85% without ([Comparing Oversight](https://arxiv.org/abs/2604.04918), 48 people) | The plan is shown, and is never treated as approval |
| Windows drawn over the whole screen hijacked 66.7% of an agent's clicks, corner ones none ([Temporal UI State Inconsistency](https://arxiv.org/html/2604.18860v1), small tests on Ubuntu) | It's small, in a corner and left out of captures. A button is checked again just before it's pressed |
| Text on the screen can take over an agent that reads it, in up to 51% of tests ([VPI-Bench](https://arxiv.org/html/2506.02456v2)) | Pages are read as text and marked as data, and actions that matter wait for a person whatever the page says |

These were read as web pages, and some only in part. Check a figure in its paper before publishing it.

## How it's built

- **The window:** `src/chaser_agent/overlay/native/ChaserOverlay.cs`, one file for the C# compiler that Windows includes. It
  hosts the page the service already serves in Microsoft's WebView2, so the browser and the app are the same interface.
- **The page:** `console/` (`app.js` for the conversation, `overlay.js` for the window, `panel.js` for memory, activity,
  permissions and schedules, `voice.js` for talking, `look.js` and `look.css` for themes, side panels and Chaser itself).
  Titles are in Mona Sans and the rest in Geist, both under the SIL Open Font License.
- **Behind it:** `attention.py` (the shared list), `memory/book.py`, `agent/record.py`, `agent/suggestions.py`, `browser/`
  and `voice.py`. None adds a dependency.
- **The browser** is driven over its own debugging connection on this computer. Chaser's script runs beside each page in a
  separate world, so the page can't see or call it.

**The window has no authority of its own.** Approvals go through the page to the service and are signed with your name, as in
the browser. The one thing it does by itself is Stop.

- **The token** comes from the Python side over a private pipe. It is never on a command line, and the page removes it from
  its address.
- **Commands** arrive on a named pipe that only your Windows account can open. They move, show or close the window. None can
  read work or approve it.
- **The page** can load only from Chaser's own address on this computer. Links open in your browser, and only over https or
  from this computer. It may use the microphone while you talk. Camera and location are refused. Nothing is kept in a browser
  profile.
- **A program running as you** can still read what you can read, and could connect to Chaser's own browser window while it's
  open. Sign in there only to the sites you want Chaser to use.

## Choosing how it thinks

The first run asks, and Settings changes it later: ChaseOS Cloud, a key of your own from any listed provider, a model on this
computer, or a Claude Code sign-in. A key is checked with the provider before it's saved, is kept encrypted for your Windows
account, and is never shown again. It's used from the next task. With reserves set up, it's used after a restart.

## The download

`chaser overlay release FOLDER --python PYTHON_FOLDER [--sign COMMAND]` makes three files from what's on the computer:

- `Chaser-Setup-VERSION.exe` installs for one person, with no administrator, in `%LOCALAPPDATA%\Programs\Chaser`. It adds a
  Start menu entry and a line in Windows' list of apps.
- `Chaser-VERSION-windows-x64.zip` is the same thing as a folder, with nothing to install.
- `SHA256SUMS.txt` has the sums of both.

**What it refuses.** A Python that isn't signed by the Python Software Foundation, a file that names the computer it was made on,
and a signing command that leaves no valid signature. A list of what's inside goes in the folder as `SBOM.spdx.json`.

**Updating** unpacks beside the old copy and changes over at the end, so a failure leaves what you had. **Removing** deletes only
the files it installed. Your settings, memories and work stay unless you tick the box, and then they go to the Recycle Bin.

**A new download can still bring up a Windows warning, signed or not.** Windows builds up trust in a file as people use it.

## The private copy

`chaser overlay package FOLDER` puts `Chaser.exe`, its own Python and the app in one folder. It uses a settings folder and a
port of its own, so it runs beside another Chaser without sharing work, keys or approvals. It carries no model key and
connects to nothing until you choose how it thinks. It isn't signed by this command. Sign `Chaser.exe` before giving a copy
to anyone.

## Not done

- **Other desktop apps.** Chaser works in web pages only. It doesn't watch the screen or use your mouse and keyboard, and "Take
  over" stays reserved until it can.
- **Frames inside a page** aren't read. Chaser says one is there.
- **Your own Chrome** is built and untested.
- **No wake word.** It listens only while you hold or lock the keys.
- **It doesn't start with Windows** unless you ask. The download can, from its icon by the clock. `chaser gateway install` starts
  only the service.
- **It doesn't update itself.** Run a newer installer over the old one.
- **Windows only.** On a Mac or Linux, `chaser open` gives the same page in a browser.
- **An app running as administrator** can cover it, and Windows keeps its shortcuts from working there.
- **Leaving it out of captures relies on Windows.** It doesn't stop a photograph of the screen.
- **A phone number, and work on the go beyond the messaging channels.** Later.
