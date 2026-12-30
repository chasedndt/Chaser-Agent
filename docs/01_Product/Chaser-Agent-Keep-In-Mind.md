# Keep in mind: reminders, watches, goals and notices

Chaser keeps three kinds of thing for you, and tells you when one of them needs a word.

| Kind | What it does | Say or type |
|---|---|---|
| Reminder | Comes at a time, or keeps coming | "Remind me at 5pm to post the film", "Keep reminding me about the next build" |
| Watch | Tells you when it changes | "Keep an eye on the new website", "Tell me when the release is done" |
| Goal | Puts its news ahead of other news | "My goal is to post every day" |

"Stop reminding me about the next build" removes one, "What are you watching?" lists them, and "Quiet for 2 hours" holds
everything back except a reminder set for an exact time. The same words work in the chat box, out loud and on the
**Keep in mind** page. They're understood by fixed rules, so they work with no AI connected. Anything else you say goes to
the conversation as usual.

## Where news comes from

Reminders need nothing else. For news about your work, another program on your computer writes a *work file*:

`<Chaser's home>/watch/work/<source>.<computer>.json`

```json
{
  "format": "chaser.work/1", "source": "my-program", "host": "my-computer", "at": 1798502400,
  "nodes": [
    {"id": "site", "kind": "project", "title": "New website", "state": "working", "done": 12, "total": 20, "changed": 1798498800},
    {"id": "form", "kind": "task", "title": "Contact form", "state": "needs_you", "changed": 1798498800}
  ],
  "links": [["form", "site", "part_of"]]
}
```

- `state` is waiting, working, needs_you, blocked, failed or finished.
- `kind` can be anything. A project, milestone or release is announced when it finishes, even if you didn't ask. A record is
  something written down, not something being done.
- Give `done` and `total` only when both were counted.
- A link carries relevance: watching the website also covers the form.
- Write to a temporary file and rename it into place.

The first file from a program is only learnt. Chaser speaks about what changes after that.

## How it stays honest and quiet

- A share done is said only from the two numbers in the file, at 50, 75 and 90 percent and at the finish.
- Time left is said only after at least three counts over a day or more, always as "about". It's what's left divided by the
  average rate up to now, so a stall makes it longer.
- At most four notices an hour that you didn't set yourself, and two suggestions a day. The most relevant go first, and what
  has waited a day is dropped.
- Words from a work file are shown as text. They can't add, change or remove anything.
- Chaser can add something for you in a conversation, but not once that conversation has read a page, a file or anything else
  from outside. The notice then says it was added in a conversation.
- Nothing runs in the background. Notices are worked out when a window asks.

## More than one computer

Choose a folder your computers already share. Each computer writes only its own file there and reads the others, so two
computers never write to one file. For each thing, the newest change wins, whatever order the files arrive in. A removed
item leaves a marker without its words, so it doesn't come back from another computer. If the folder is away, everything is
kept here and goes out with the next change.

The folder's other users can read what you keep in it. Anything that looks like a key or password is refused.

## Routes

All need the page's token. `GET /v1/agent/watch`, `GET /v1/agent/watch/notices`, and `POST` to `/v1/agent/watch/` followed by
`say`, `add`, `remove`, `answer` or `share`. The code is `src/chaser_agent/watch.py`. `scripts/check_mind.py` uses the page in
a hidden browser.
