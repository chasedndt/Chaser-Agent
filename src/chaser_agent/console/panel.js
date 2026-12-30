// Memory, Activity, Permissions, Schedules and Keep in mind: what Chaser remembers, what it did, what it may do, what runs
// by itself and what it watches for you. Everything here is read from the service when you open it, and every change is your own press.
// Loaded first: app.js and voice.js borrow the small helpers at the end.
(() => {
  const $ = (id) => document.getElementById(id);
  let hud = null;
  let shown = '';  // which view is open; '' is the conversation
  let session = null;
  const state = { group: '', query: '', session: '', sessionTitle: '', openMemory: '', topic: '' };

  // Hidden characters can make a request read differently from what would run, so they're shown as code points.
  const HIDDEN = /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u00ad\u061c\u180e\u200b\u200e\u200f\u2028-\u202e\u2060-\u206f\ufeff\u{e0000}-\u{e007f}]|(?<=[\u0000-\u007f])[\u200c\u200d]|[\u200c\u200d](?=[\u0000-\u007f])/gu;
  function visible(text) {
    return String(text).replace(/\r\n/g, '\n').replace(HIDDEN, (c) => `‹U+${c.codePointAt(0).toString(16).toUpperCase().padStart(4, '0')}›`);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = visible(text);
    return node;
  }

  function button(className, text, act, label, picture) {
    const node = el('button', className, picture ? undefined : text);
    node.type = 'button';
    if (picture) node.append(window.chaserLook.icon(picture), ...(text ? [el('span', '', text)] : []));
    if (label) { node.setAttribute('aria-label', label); node.title = label; }
    node.addEventListener('click', act);
    return node;
  }

  const plural = (count, one, many) => `${count.toLocaleString()} ${count === 1 ? one : many || `${one}s`}`;
  const when = (stamp) => new Date(typeof stamp === 'number' ? stamp * 1000 : stamp);
  const clock = (stamp) => when(stamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

  function day(stamp) {
    const date = when(stamp);
    const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(date).setHours(0, 0, 0, 0)) / 86400000);
    if (days === 0) return 'Today';
    if (days === 1) return 'Yesterday';
    if (days === -1) return 'Tomorrow';
    return date.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' });
  }

  function facts(rows) {
    const list = el('dl', 'facts');
    for (const [name, value] of rows) if (value) list.append(el('dt', '', name), value instanceof Node ? (() => { const cell = el('dd'); cell.append(value); return cell; })() : el('dd', '', value));
    return list;
  }

  function section(title, note, className) {
    const box = el('section', `section${className ? ` ${className}` : ''}`);
    const head = el('h3', '', title);
    if (note) head.append(el('small', '', note));
    box.append(head);
    return box;
  }

  function item(title, line, ...acts) {
    const row = el('div', 'item');
    const words = el('div', 'words');
    words.append(el('b', '', title));
    if (line) words.append(el('small', '', line));
    const doing = el('div', 'acts');
    doing.append(...acts);
    row.append(words, doing);
    return row;
  }

  function toggle(on, label, act) {
    const node = button('switch', '', () => act(node.getAttribute('aria-checked') !== 'true', node), label);
    node.setAttribute('role', 'switch');
    node.setAttribute('aria-checked', String(on));
    return node;
  }

  function oneOf(options, chosen, label, act) {
    const box = el('span', 'one-of');
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', label);
    for (const [value, words] of options) {
      const choice = button('', words, () => value !== chosen && act(value));
      choice.dataset.value = value;
      choice.setAttribute('aria-pressed', String(value === chosen));
      box.append(choice);
    }
    return box;
  }

  // The first press asks, the second does it. It forgets the first after a few seconds.
  function sure(words, again, act) {
    let armed = 0;
    const node = button('link danger', words, () => {
      if (Date.now() - armed < 5000) { act(); return; }
      armed = Date.now();
      node.textContent = again;
      setTimeout(() => { node.textContent = words; }, 5000);
    });
    return node;
  }

  // --- The frame every view sits in. ---

  function frame(title, ...right) {
    const head = el('header', 'view-head');
    const name = el('h2', '', title);
    name.id = 'view-title';
    const doing = el('div', 'acts');
    doing.append(...right, button('ghost view-close', '', () => open(''), 'Close', 'close'));
    head.append(name, doing);
    const body = el('div', 'view-body');
    $('view').replaceChildren(head, body);
    return body;
  }

  const said = (body) => { const line = el('p', 'said-so'); line.setAttribute('role', 'status'); body.append(line); return line; };

  function tell(line, text, bad) { line.className = `said-so ${bad ? 'fail' : 'ok'}`; line.textContent = text; }

  function open(name, options) {
    shown = name && name !== 'chat' ? name : '';
    Object.assign(state, options || {});
    $('view').hidden = !shown;
    for (const link of $('menu').querySelectorAll('[data-view]')) {
      if (link.dataset.view === (shown || 'chat')) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    if (!shown) { $('view').replaceChildren(); hud.page(); return; }
    hud.opening(shown);
    hud.page();
    VIEWS[shown]().catch((error) => { const body = $('view').querySelector('.view-body'); if (body) tell(said(body), error.message, true); });
  }

  // --- Memory: topics, each with a title, a summary and what's under it. ---

  const SENSITIVE = 'sensitive';

  async function memory() {
    const line = el('p', 'said-so');
    line.setAttribute('role', 'status');
    const view = await hud.api('/v1/agent/memory');
    if (shown !== 'memory') return;
    count(view);
    const body = frame('Memory',
      button('link icon-text', 'Tidy up', () => tidyUp(line), 'Have Chaser suggest better headings, summaries and what to merge. You decide.', 'spark'),
      button('link icon-text', 'Memory settings', () => hud.settings('memory'), '', 'sliders'));
    const redo = (words) => memory().then(() => { const next = $('view').querySelector('.said-so'); if (next && words) tell(next, words); });
    // Something sensitive comes back as a question about that one memory, never a quiet yes.
    const act = (path, value, words) => hud.api(`/v1/agent/memory/${path}`, value).then((result) => { if (path === 'topic') state.topic = result.key; if (result && result.topic_key && (path === 'add' || state.topic)) state.topic = result.topic_key; return redo(words); }).catch((error) => {
      if (error.code !== SENSITIVE) { tell(line, error.message, true); return; }
      line.className = 'said-so fail';
      line.replaceChildren(document.createTextNode(`${error.message} `), button('control', 'Keep this one', () => act(path, { ...value, allow: true }, words)), document.createTextNode('  '), button('link', 'Leave it out', () => { line.textContent = ''; }));
    });

    const many = view.kept.length;
    const top = el('div', 'memory-top');
    top.append(el('p', 'lead', view.paused ? 'Memory is off. Nothing is used or suggested, and nothing was deleted.'
      : many ? `${plural(many, 'memory', 'memories')} in ${plural(view.topics.length, 'topic')}. They stay on this computer, and each task shows which ones it used and why.`
        : 'What Chaser knows about you. It stays on this computer, and only what you keep is ever used.'));
    if (view.paused) top.append(button('control', 'Turn memory on', () => act('switch', { name: 'use', on: true }, 'Memory is on.')));
    body.append(top);

    // What's waiting for you to decide sits beside the topics, not on top of them.
    const waiting = el('section', 'waiting');
    if (view.settings.noticed) waiting.append(care(view.settings, act));
    if (view.suggested.length) waiting.append(hopes(view, act));
    if (view.tidy) waiting.append(tidyPlan(view, act));
    const decide = waiting.childElementCount > 0;

    const first = form('add-first', 'Tell Chaser something to remember', (text) => act('add', { text }, 'Remembered.'));
    body.append(first, line);
    if (!many) {
      if (decide) body.append(waiting);
      else body.append(el('p', 'lead', 'As you work, Chaser suggests things worth keeping: how you like answers written, what a project is called, who does what. You can also bring your memories over from another assistant in Memory settings.'));
      return;
    }

    if (state.openMemory) { const found = view.kept.find((row) => row.id === state.openMemory); if (found) state.topic = found.topic_key; }
    const chosen = view.topics.find((topic) => topic.key === state.topic);
    const book = el('div', `book${chosen ? ' reading' : ''}`);
    const shelves = el('div', 'shelves');
    const open1 = chosen || (decide ? null : [...view.topics].sort((a, b) => b.memories.length - a.memories.length)[0]);
    if (decide) {
      const row = button('topic to-decide', '', () => { state.topic = ''; memory(); });
      const name = el('b', '', 'For you to decide');
      name.append(el('small', '', String(view.suggested.length + (view.tidy ? 1 : 0) + (view.settings.noticed ? 1 : 0))));
      row.append(name, el('span', '', 'Nothing is kept or changed until you say.'));
      if (!open1) row.setAttribute('aria-current', 'true');
      shelves.append(row);
    }
    for (const [kind, title] of Object.entries(view.kinds)) {
      const inside = view.topics.filter((topic) => topic.kind === kind);
      if (!inside.length) continue;
      const shelf = el('div', 'shelf');
      shelf.append(el('h4', '', title));
      for (const topic of inside) {
        const row = button('topic', '', () => { state.topic = topic.key; memory(); });
        const name = el('b', '', topic.title);
        name.append(el('small', '', topic.memories.length === 1 ? '' : String(topic.memories.length)));
        row.append(name, el('span', '', topic.summary));
        if (open1 && topic.key === open1.key) row.setAttribute('aria-current', 'true');
        shelf.append(row);
      }
      shelves.append(shelf);
    }
    book.append(shelves, open1 ? openTopic(open1, view, act) : waiting);
    body.append(book);
    requestAnimationFrame(() => { for (const box of book.querySelectorAll('textarea.summary')) fitTo(box); });
  }

  function fitTo(box) { box.style.height = 'auto'; box.style.height = `${box.scrollHeight}px`; }

  function form(className, words, act) {
    const node = el('form', className);
    const input = el('input');
    input.type = 'text';
    input.maxLength = 1000;
    input.placeholder = words;
    input.setAttribute('aria-label', words);
    node.append(input);
    node.addEventListener('submit', (event) => { event.preventDefault(); if (input.value.trim()) act(input.value.trim()); });
    return node;
  }

  function careMark(names) {
    const node = el('span', 'care-mark');
    node.append(window.chaserLook.icon('lock'), names.join(', '));
    return node;
  }

  // Chaser left something out because of what it was about. It says so once, by subject and never by words.
  function care(settings, act) {
    const box = el('section', 'offer care');
    const head = el('h3', '', '');
    head.append(window.chaserLook.icon('lock'), 'Should Chaser remember sensitive things?');
    const doing = el('div', 'acts');
    doing.append(button('control', 'Yes, it may suggest them', () => act('switch', { name: 'sensitive', on: true }, 'On. You still choose what\'s kept.')), button('link', 'No, leave them out', () => act('noticed', {}, 'Left out.')));
    box.append(head, el('p', 'lead', `Something you said was about ${settings.noticed}, so Chaser didn't keep it. If you say yes, it can suggest things like that and you decide each time.`), doing);
    return box;
  }

  function hopes(view, act) {
    const box = el('section', 'offer');
    const head = el('h3', '', '');
    head.append(window.chaserLook.icon('memory'), view.suggested.length === 1 ? 'Worth remembering?' : `${view.suggested.length} things worth remembering?`);
    box.append(head);
    for (const row of view.suggested.slice(0, 12)) {
      const node = el('div', 'hope');
      const words = el('div', 'words');
      words.append(el('small', '', row.topic), el('b', '', row.text));
      if (row.sensitive.length) words.append(careMark(row.sensitive));
      if (row.why) words.append(el('small', '', row.why));
      const doing = el('div', 'acts');
      doing.append(button('control', 'Keep', () => act('keep', { id: row.id }, `Kept under ${row.topic}.`)), button('link', 'Change', () => edit(node, row, view, act)), button('link', 'No', () => act('decline', { id: row.id }, 'Gone. It won\'t be suggested again.')));
      node.append(words, doing);
      box.append(node);
    }
    if (view.suggested.length > 2) { const all = el('div', 'acts'); all.append(button('link', `Keep all ${view.suggested.length}`, () => act('keep-all', {}, 'Kept.'))); box.append(all); }
    return box;
  }

  function openTopic(topic, view, act) {
    const box = el('section', 'open-topic');
    box.append(button('link icon-text back', 'All topics', () => { state.topic = ''; memory(); }, '', 'back'));
    const title = el('input', 'title');
    title.type = 'text';
    title.value = topic.title;
    title.maxLength = 60;
    title.setAttribute('aria-label', 'The topic\'s title');
    title.addEventListener('change', () => (title.value.trim() ? act('topic', { key: topic.key, title: title.value.trim() }, 'Renamed.') : (title.value = topic.title)));
    title.addEventListener('keydown', (event) => { if (event.key === 'Enter') title.blur(); });
    const summary = el('textarea', 'summary');
    summary.rows = 1;
    summary.maxLength = 500;
    summary.value = topic.written ? topic.summary : '';
    summary.placeholder = topic.memories.length > 1 ? 'Add a summary, or press Tidy up and Chaser will suggest one' : 'Add a summary';
    summary.setAttribute('aria-label', 'The topic\'s summary');
    summary.addEventListener('input', () => fitTo(summary));
    summary.addEventListener('change', () => act('topic', { key: topic.key, summary: summary.value.trim() }, 'Saved.'));
    const used = topic.used ? `used ${topic.used === 1 ? 'once' : `${topic.used} times`}, last ${day(topic.last_used).toLowerCase()}` : 'not used yet';
    box.append(title, el('p', 'where', `${topic.kind_label}, ${used}`), summary);
    for (const row of topic.memories) {
      const node = el('div', 'kept');
      const words = button('', '', () => detail(node, row, view, act));
      words.append(row.text);
      if (row.sensitive.length) words.append(el('small', '', ''), careMark(row.sensitive));
      node.append(words);
      box.append(node);
      if (state.openMemory === row.id) { state.openMemory = ''; detail(node, row, view, act); requestAnimationFrame(() => node.scrollIntoView({ block: 'center' })); }
    }
    box.append(form('add-here', `Add to ${topic.title}`, (text) => act('add', { text, kind: topic.kind, topic: topic.title }, 'Remembered.')));
    if (topic.memories.length > 1) box.append(sure('Delete this topic', `Press again to delete all ${topic.memories.length}`, () => act('delete-topic', { key: topic.key }, 'Deleted.')));
    return box;
  }

  function choose(label, options, chosen) {
    const box = el('select');
    box.setAttribute('aria-label', label);
    for (const [value, words] of options) { const option = el('option', '', words); option.value = value; box.append(option); }
    box.value = chosen;
    return box;
  }

  function edit(row, value, view, act) {
    const old = row.querySelector('.more');
    if (old) { old.remove(); return null; }
    const more = el('div', 'more');
    const words = el('textarea');
    words.value = value.text;
    words.maxLength = 1000;
    words.setAttribute('aria-label', 'The memory\'s words');
    const kind = choose('What it\'s about', Object.entries(view.kinds), value.kind);
    const topic = el('input');
    topic.type = 'text';
    topic.value = value.topic;
    topic.maxLength = 60;
    topic.setAttribute('aria-label', 'The topic it\'s under');
    topic.setAttribute('list', 'topic-names');
    const names = el('datalist');
    names.id = 'topic-names';
    names.append(...view.topics.map((one) => { const option = el('option'); option.value = one.title; return option; }));
    const line = el('div', 'acts');
    line.append(button('control', 'Save', () => words.value.trim() && act('keep', { id: value.id, text: words.value.trim(), kind: kind.value, topic: topic.value.trim() }, 'Saved.')), button('link', 'Close', () => more.remove()));
    const where = el('div', 'field');
    where.append(topic, kind, names);
    more.append(words, where, line);
    row.append(more);
    words.focus();
    return { more, line };
  }

  async function detail(row, value, view, act) {
    const made = edit(row, value, view, act);
    if (!made) return;
    made.line.append(sure('Delete', 'Press again to delete', () => act('delete', { id: value.id }, 'Deleted.')));
    const full = await hud.api(`/v1/agent/memory/${encodeURIComponent(value.id)}`);
    const from = { you: 'You added it', import: 'You brought it in' }[full.added_by] || full.why;
    const rows = [['Where it came from', from], ['Kept', full.changed_at && `${day(full.changed_at)}, ${clock(full.changed_at)}`]];
    for (const earlier of full.earlier) rows.push(['It used to say', earlier.text]);
    made.more.append(facts(rows));
    if (full.used_in.length) {
      const list = el('div');
      list.append(el('small', 'quiet', `Used in ${plural(full.used, 'task')}`));
      for (const use of full.used_in.slice(0, 8)) {
        const go = button('pick', '', () => { open(''); hud.select(use.session_id); });
        go.append(el('b', '', use.title || 'An earlier task'), el('small', '', use.why));
        go.title = `${day(use.at)}, ${clock(use.at)}`;
        list.append(go);
      }
      made.more.append(list);
    }
  }

  // --- Tidying. Chaser works out better headings, summaries and merges as a task; nothing changes until you apply it. ---

  function tidyUp(line) {
    hud.api('/v1/agent/sessions', { message: 'Tidy my memories: better topic titles, a short summary for each, and anything to merge.', title: 'Tidy memory', workflow: 'tidy-memory', job: { interactive: true } })
      .then((made) => { open(''); hud.select(made.id); }).catch((error) => tell(line, error.message, true));
  }

  function tidyPlan(view, act) {
    const plan = view.tidy;
    const text = new Map(view.kept.map((row) => [row.id, row]));
    const box = el('section', 'offer');
    const head = el('h3', '', '');
    head.append(window.chaserLook.icon('spark'), 'Chaser has tidied this up. Use it?');
    box.append(head);
    for (const group of plan.topics) {
      const node = el('div', 'change');
      node.append(el('b', '', group.title), el('p', '', group.summary), el('small', 'quiet', `${plural(group.ids.filter((id) => text.has(id)).length, 'memory', 'memories')} under it`));
      box.append(node);
    }
    for (const merge of plan.merges) {
      const node = el('div', 'change');
      node.append(el('b', '', 'Merge into one'), ...merge.from.map((words) => { const old = el('p'); old.append(el('del', '', words)); return old; }));
      const now = el('p');
      now.append(el('ins', '', merge.text));
      node.append(now);
      box.append(node);
    }
    const drop = new Set();
    for (const old of plan.outdated) {
      if (!text.has(old.id)) continue;
      box.append(item(old.text, `May be out of date. ${old.why}`, el('small', 'quiet', 'Delete it'), toggle(false, `Delete: ${old.text}`, (on, node) => { node.setAttribute('aria-checked', String(on)); if (on) drop.add(old.id); else drop.delete(old.id); })));
    }
    const doing = el('div', 'acts');
    doing.append(button('main', 'Use this', () => act('tidy', { apply: true, delete: [...drop] }, 'Tidied.')), button('link', 'Leave it as it was', () => act('tidy', { apply: false }, 'Nothing was changed.')));
    box.append(doing);
    return box;
  }

  // Settings, Memory: what it may do, what it may not, and taking it with you.
  async function memorySettings(body, again) {
    const [view, line] = [await hud.api('/v1/agent/memory'), el('p', 'said-so')];
    const act = (path, value, words) => hud.api(`/v1/agent/memory/${path}`, value).then((result) => again().then(() => { const next = $('settings-body').querySelector('.said-so'); if (next) tell(next, typeof words === 'function' ? words(result) : words); })).catch((error) => tell(line, error.message, true));
    const { settings } = view;
    const flip = (name, on, words) => act('switch', { name, on }, words);
    body.append(el('p', 'big', 'What may Chaser remember?'), el('p', 'hint', 'Memories stay on this computer. Chaser suggests, you keep or refuse, and you can change or delete any of them.'));
    window.chaserPanel.quicker(body);
    body.append(line,
      item('Use memories in tasks', settings.use ? 'Each task shows which ones it used and why.' : 'Off. Nothing is used or suggested, and nothing was deleted.', toggle(settings.use, 'Use memories in tasks', (on) => flip('use', on, on ? 'Memory is on.' : 'Memory is off. Nothing was deleted.'))),
      item('Suggest new memories', 'When you mention something lasting, Chaser asks whether to keep it.', toggle(settings.suggest, 'Suggest new memories', (on) => flip('suggest', on, on ? 'Chaser will suggest.' : 'Chaser won\'t suggest any more.'))),
      item('Include sensitive things', `${settings.subjects.join(', ')}. When this is off, Chaser leaves them out and tells you it did. When it's on, you still choose each one, and it's used only in a task it bears on.`, toggle(settings.sensitive, 'Include sensitive things', (on) => flip('sensitive', on, on ? 'Chaser may suggest them now.' : 'Off. The ones you have are kept, and only those you said yes to one by one are used.'))));
    if (settings.sensitive_kept && !settings.sensitive) body.append(item(`${plural(settings.sensitive_kept, 'sensitive memory is', 'sensitive memories are')} still here`, 'You can leave them, or delete them for good.', sure('Delete them', 'Press again to delete', () => act('delete-sensitive', { confirm: true }, 'Deleted.'))));
    const never = el('ul', 'plain never');
    never.append(...settings.never.map((words) => el('li', '', words)));
    body.append(el('h3', '', 'Never kept, even if you ask'), never);

    body.append(el('h3', '', 'Take it with you'));
    const out = item('Take a copy', 'Everything kept, as plain text any assistant can read.', button('control', 'Save a copy', () => hud.api('/v1/agent/memory/export').then((made) => {
      const link = el('a');
      link.href = URL.createObjectURL(new Blob([made.text], { type: 'text/markdown' }));
      link.download = 'chaser-memory.md';
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    }).catch((error) => tell(line, error.message, true))));
    body.append(out);
    const all = view.kept.length + view.suggested.length;
    if (all) body.append(item('Delete every memory', 'It can\'t be undone. Tasks that already ran keep what they were told in their own files.', sure('Delete all', `Press again to delete ${all}`, () => act('delete-all', { confirm: true }, 'Everything was deleted.'))));
  }

  function count(view) {
    const badge = $('memory-count');
    const waiting = view.suggested.length + (view.tidy ? 1 : 0) + (view.settings.noticed ? 1 : 0);
    badge.hidden = !waiting;
    badge.textContent = String(waiting);
    badge.title = 'Waiting for you to decide';
  }

  // --- Activity. ---

  const times = (count) => (count === 1 ? 'once' : count === 2 ? 'twice' : `${count} times`);

  const TABS = [['', 'Everything'], ['site', 'Websites'], ['file', 'Files made'], ['action', 'Actions'], ['decision', 'Your decisions'], ['refused', 'Refused'], ['memory', 'Memory']];

  async function activity() {
    const body = frame('Activity');
    const lead = el('p', 'lead', 'Where Chaser went, what it did and who said yes, from the receipt each task keeps.');
    const find = el('input');
    find.type = 'search';
    find.placeholder = 'Search everything Chaser has done';
    find.setAttribute('aria-label', find.placeholder);
    find.value = state.query;
    const field = el('div', 'field');
    field.append(find);
    const tabs = el('nav', 'tabs');
    const list = el('div');
    const line = el('p', 'said-so');
    const only = el('p', 'only');  // when it was opened from one task
    only.hidden = !state.session;
    only.append(el('span', '', 'Only this task: '), el('b', '', state.sessionTitle), button('link', 'Show every task', () => open('activity', { session: '', query: '', group: '' })));
    body.append(lead, only, field, tabs, list, line);

    const show = async (before) => {
      const query = new URLSearchParams({ limit: '60', group: state.group, q: state.query, session: state.session, before: before || '' });
      const found = await hud.api(`/v1/agent/record?${query}`);
      if (shown !== 'activity') return;
      if (!before) { list.replaceChildren(); list.dataset.day = ''; }
      const old = list.querySelector('.more-rows');
      if (old) old.remove();
      for (const row of found.rows) {
        const name = day(row.at);
        if (name !== list.dataset.day) { list.dataset.day = name; list.append(el('h3', 'day', name)); }
        list.append(log(row));
      }
      if (!found.rows.length && !before) list.append(el('p', 'quiet section', state.query || state.group ? 'Nothing matches.' : 'Nothing yet. Everything Chaser does will be here.'));
      if (found.more) list.append(button('link more-rows section', 'Show earlier', () => show(found.rows[found.rows.length - 1].at).catch((error) => tell(line, error.message, true))));
    };
    const drawTabs = () => tabs.replaceChildren(...TABS.map(([group, words]) => {
      const tab = button(`tab${group === state.group ? ' on' : ''}`, words, () => { state.group = group; drawTabs(); show('').catch((error) => tell(line, error.message, true)); });
      tab.setAttribute('aria-pressed', String(group === state.group));
      return tab;
    }));
    let typing = 0;
    find.addEventListener('input', () => { clearTimeout(typing); typing = setTimeout(() => { state.query = find.value.trim(); show('').catch((error) => tell(line, error.message, true)); }, 250); });
    drawTabs();
    const [total] = await Promise.all([hud.api('/v1/agent/record/summary'), show('')]);
    if (shown !== 'activity') return;
    if (total.tasks) {
      const parts = [`${plural(total.tasks, 'task')} since ${when(total.since).toLocaleDateString([], { day: 'numeric', month: 'long' })}.`];
      const said2 = [total.yes && `yes ${times(total.yes)}`, total.no && `no ${times(total.no)}`].filter(Boolean).join(' and ');
      if (said2) parts.push(`You said ${said2}.`);
      if (total.refused) parts.push(`The rules refused ${plural(total.refused, 'request')}.`);
      lead.textContent = parts.join(' ');
      const used = section('What it was used with');
      used.append(facts([['Thinking', total.models.map((row) => `${row.name} (${row.times})`).join(', ')], ['Tools', total.tools.slice(0, 8).map((row) => `${row.name} (${row.times})`).join(', ')]]));
      const check = section('Are the receipts intact?');
      const words = el('small', '', 'Every entry carries the one before it, so a changed or missing line shows up. This reads them all again from disk.');
      const row = el('div', 'item');
      const box = el('div', 'words');
      box.append(el('b', '', 'Read them all again'), words);
      row.append(box, button('control', 'Check now', () => {
        words.textContent = 'Reading…';
        hud.api('/v1/agent/record/check').then((result) => {
          words.textContent = result.ok ? `Checked ${plural(result.events, 'entry', 'entries')} in ${plural(result.checked, 'receipt')}. Nothing has been changed.`
            : `${plural(result.broken.length, 'receipt doesn\'t', 'receipts don\'t')} add up: ${result.broken.map((broken) => broken.title).join(', ')}.`;
        }).catch((error) => { words.textContent = error.message; });
      }));
      check.append(row);
      body.append(used, check);
    }
  }

  // An answer's first lines, without the marks that only shape it in the chat.
  const plain = (text) => text.replace(/\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/\*\*|`|\s?\[[^\]]*$/g, '');

  function log(row) {
    // As data, not class names: a "yes" row once picked up the yes button's amber.
    const node = button('log', '', () => {
      const next = node.nextElementSibling;
      if (next && next.classList.contains('more')) { next.remove(); return; }
      const more = el('div', 'more');
      const go = button('link', row.title, () => { open(''); hud.select(row.session); });
      more.append(facts([['Task', go], ['Website', row.site], ['Went to', row.to], ['Asked by', row.asked_by], ['Allowed by', row.by], ['Result', { ok: 'It worked', error: 'It didn\'t work', unknown: 'Not sure it went', denied: 'Refused', running: 'Never finished' }[row.status]], ['Took', row.seconds ? `${row.seconds.toFixed(1)} seconds` : ''], ['Warning', row.warning]]));
      if (row.file && row.status === 'ok') more.append(button('link', 'Open the file', () => hud.openFile(row.file, row.session)));
      if (row.args && Object.keys(row.args).length) more.append(el('pre', '', JSON.stringify(row.args, null, 1)));
      for (const used of row.memories || []) more.append(button('link', used.why, () => open('memory', { openMemory: used.id })));
      if (row.call_id) {
        const back = el('pre', '', '…');
        more.append(el('small', 'quiet', 'What came back'), back);
        hud.api(`/v1/agent/sessions/${row.session}/outputs/${row.call_id}`).then((value) => { back.textContent = value.text.slice(0, 6000); }).catch(() => { back.textContent = 'Nothing was saved for this.'; });
      }
      node.after(more);
    });
    Object.assign(node.dataset, { group: row.group, status: row.status });
    const words = el('span', 'words');
    words.append(el('b', '', row.words));
    if (row.detail) words.append(el('span', '', ` ${row.group === 'task' ? plain(row.detail) : row.detail}`));
    node.append(el('time', '', clock(row.at)), words, el('small', '', row.group === 'decision' ? row.by : row.status === 'error' ? 'Didn\'t work' : ''));
    return node;
  }

  // --- Permissions. ---

  const ASKS = { never: 'Doesn\'t ask', first: 'Asks, and you can allow it for a task', always: 'Asks every time', by_site: 'Follows your website rules' };
  const RULES = [['allow', 'Allow'], ['ask', 'Ask'], ['block', 'Block']];
  const BROWSERS = [['own', 'Its own window'], ['mine', 'My Chrome'], ['off', 'Off']];
  const BROWSER_WORDS = {
    own: 'Chaser opens its own browser window. Your mouse, keyboard and tabs stay yours. Sign in there to the sites you want it to use.',
    mine: 'Chaser opens tabs in your own Chrome, signed in as you, and touches only those tabs. In Chrome 144 or later, switch on remote debugging at chrome://inspect/#remote-debugging. Chrome then asks you each time.',
    off: 'Chaser can\'t open web pages.',
  };

  async function permissions() {
    const body = frame('Permissions');
    const view = await hud.api('/v1/agent/permissions');
    if (shown !== 'permissions') return;
    const line = el('p', 'said-so');
    const act = (path, value, words) => hud.api(`/v1/agent/permissions/${path}`, value).then(() => permissions()).then(() => { const next = $('view').querySelector('.said-so'); if (next) tell(next, words); }).catch((error) => tell(line, error.message, true));
    body.append(el('p', 'lead', 'What Chaser may do, what it asks about and what it never does. Only you can change these.'), line);

    const web = section('Using websites');
    web.append(el('p', 'lead', BROWSER_WORDS[view.browser.chosen]));
    const choice = el('div', 'field');
    choice.append(oneOf(BROWSERS, view.browser.chosen, 'Which browser Chaser uses', (mode) => act('browser', { mode }, 'Saved. It takes effect the next time Chaser starts.')));
    web.append(choice);
    if (view.browser.restart) web.append(el('p', 'lead', 'This takes effect the next time Chaser starts.'));
    body.append(web);

    if (view.browser.mode !== 'off') {
      const sites = section('Websites');
      sites.append(el('p', 'lead', 'Allow skips the question about opening a site. Sending, buying, posting and deleting still ask, on every site.'));
      const add = el('form', 'field');
      const name = el('input');
      name.type = 'text';
      name.placeholder = 'Add a site, such as github.com';
      name.setAttribute('aria-label', 'A site\'s address');
      const blocked = button('link', 'Block', () => name.value.trim() && act('site', { site: name.value.trim(), rule: 'block' }, 'Blocked.'));
      const allowed = button('control', 'Allow', () => {});
      allowed.type = 'submit';
      add.addEventListener('submit', (event) => { event.preventDefault(); if (name.value.trim()) act('site', { site: name.value.trim(), rule: 'allow' }, 'Allowed.'); });
      add.append(name, allowed, blocked);
      sites.append(add);
      const visited = Object.fromEntries(view.visited.map((row) => [row.site, row]));
      const ruled = new Set(view.sites.map((row) => row.site));
      const rows = [...view.sites, ...view.visited.filter((row) => !ruled.has(row.site)).slice(0, 12).map((row) => ({ site: row.site, rule: 'ask' }))];
      for (const row of rows) {
        const seen = visited[row.site];
        const parts = [seen && `Last used ${day(seen.last).toLowerCase()}.`, row.set_by && `Set by ${row.set_by}.`].filter(Boolean).join(' ');
        sites.append(item(row.site, parts, oneOf(RULES, row.rule, `Rule for ${row.site}`, (rule) => act('site', { site: row.site, rule }, `${row.site}: ${{ allow: 'allowed', ask: 'asks first', block: 'blocked' }[rule]}.`))));
      }
      if (!rows.length) sites.append(el('p', 'lead', 'No sites yet. Chaser asks before its first visit to each one.'));
      body.append(sites);
    }

    const pair = el('div', 'pair');
    for (const [title, lines] of [['Always asks you', view.always_asks], ['Never does', view.never]]) {
      const box = section(title);
      const list = el('ul', `plain${title === 'Never does' ? ' never' : ''}`);
      list.append(...lines.map((words) => el('li', '', words)));
      box.append(list);
      pair.append(box);
    }
    body.append(pair);

    const tools = section('Tools', 'Switch one off and Chaser can\'t use it at all');
    for (const row of view.tools.filter((tool) => tool.used)) {
      const node = item(row.words, `${ASKS[row.asks]}. ${row.effect}.`, toggle(!row.off, row.words, (on) => act('tool', { tool: row.id, on }, on ? 'Switched on.' : 'Switched off.')));
      if (row.off) node.classList.add('off');
      tools.append(node);
    }
    body.append(tools);
  }

  // --- Schedules. ---

  const RAN = { started: 'Started', skipped: 'Skipped', missed: 'Missed', failed: 'Couldn\'t start' };

  async function schedules() {
    const body = frame('Schedules');
    const view = await hud.api('/v1/agent/schedules');
    if (shown !== 'schedules') return;
    const line = el('p', 'said-so');
    const act = (path, value, words) => hud.api(`/v1/agent/schedules/${path}`, value).then(() => schedules()).then(() => { const next = $('view').querySelector('.said-so'); if (next) tell(next, words); }).catch((error) => tell(line, error.message, true));
    body.append(el('p', 'lead', 'Work Chaser starts by itself while it\'s running. A scheduled task still asks for your yes when it needs one, and waits.'));
    const plan = el('form', 'field stack');
    const what = el('textarea');
    what.placeholder = 'What to do, such as: summarise what my agents finished overnight';
    what.setAttribute('aria-label', 'What to do');
    const time = el('input');
    time.type = 'text';
    time.placeholder = 'When, such as: weekdays 08:00';
    time.setAttribute('aria-label', 'When to run it');
    what.value = state.plan ? state.plan.message : '';
    time.value = state.plan ? state.plan.when : '';
    state.plan = null;
    const save = button('main', 'Add', () => {});
    save.type = 'submit';
    plan.append(what, time, save);
    plan.addEventListener('submit', (event) => { event.preventDefault(); act('add', { message: what.value, when: time.value }, 'Added.'); });
    body.append(plan, line);
    if (!view.running) body.append(el('p', 'lead', 'Schedules aren\'t running in this service.'));
    const box = section('Planned');
    for (const row of view.schedules) {
      const next = row.enabled === false ? 'Off' : row.next_run_epoch ? `Next: ${day(row.next_run_epoch).toLowerCase()} at ${clock(row.next_run_epoch)}` : 'No next time';
      const node = item(row.name, `${next}. Runs ${row.when}${row.standing_grant && row.standing_grant.length ? `. Allowed ahead of time: ${row.standing_grant.join(', ')}` : ''}`,
        button('link', 'Run now', () => act('run', { id: row.id }, 'Started.')), sure('Remove', 'Press again', () => act('remove', { id: row.id }, 'Removed.')),
        toggle(row.enabled !== false, row.name, (on) => act('enable', { id: row.id, on }, on ? 'Switched on.' : 'Switched off.')));
      if (row.enabled === false) node.classList.add('off');
      box.append(node);
    }
    if (!view.schedules.length) box.append(el('p', 'lead', 'Nothing is planned.'));
    body.append(box);
    if (view.history.length) {
      const past = section('What ran');
      for (const row of view.history.slice(0, 12)) {
        const at = row.at || row.due_at || row.started_at;
        const known = view.schedules.find((one) => one.id === row.schedule);
        const go = row.session ? [button('link', 'Open', () => { open(''); hud.select(row.session); })] : [];
        past.append(item(row.name || (known && known.name) || 'A removed schedule', [RAN[row.result || row.status] || row.result || row.status, at && `${day(at).toLowerCase()} at ${clock(at)}`, row.reason].filter(Boolean).join(', '), ...go));
      }
      body.append(past);
    }
  }

  // --- Keep in mind: reminders, what to watch and your goals. The same words work here, in the chat and out loud. ---

  const TONES = { reminder: 'Reminder', progress: 'Progress', finished: 'Finished', failed: 'Failed', needs_you: 'Needs you', suggestion: 'Idea' };
  const ANSWERS = { done: 'Done', later: 'In an hour', stop: 'Stop', watch: 'Keep an eye on it' };

  async function mind(note) {
    const body = frame('Keep in mind');
    const [view, { notices }] = await Promise.all([hud.api('/v1/agent/watch'), hud.api('/v1/agent/watch/notices')]);
    if (shown !== 'mind') return;
    const line = el('p', 'said-so');
    line.setAttribute('role', 'status');
    if (note) tell(line, note);
    const act = (path, value, words) => hud.api(`/v1/agent/watch/${path}`, value).then(() => mind(words)).catch((error) => tell(line, error.message, true));
    body.append(el('p', 'lead', 'Tell Chaser what to remember, watch and work towards. It works here, in the chat and out loud.'));
    const ask = el('form', 'field');
    const what = el('input');
    what.type = 'text';
    what.maxLength = 400;
    what.placeholder = 'Such as: remind me at 5pm to post the film';
    what.setAttribute('aria-label', 'What to keep in mind');
    const add = button('main', 'Add', () => {});
    add.type = 'submit';
    ask.append(what, add);
    ask.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (!what.value.trim()) return;
      try {
        const said = await hud.api('/v1/agent/watch/say', { text: what.value });
        if (said.did === 'added' || said.did === 'removed' || said.did === 'quiet') { await mind(said.words); $('view').querySelector('form input').focus(); return; }
        tell(line, said.words || 'Start with: remind me to, keep an eye on, tell me when, or my goal is.', said.did === 'not_mine');
      } catch (error) { tell(line, error.message, true); }
    });
    body.append(ask, line);
    if (notices.length) {
      const now = section('Now');
      for (const row of notices) {
        const name = (one) => (one === 'done' && row.tone !== 'reminder' ? 'Got it' : ANSWERS[one]);
        const acts = row.can.map((one) => button('link', name(one), () => act('answer', { id: row.id, do: one }, one === 'stop' ? 'Stopped.' : 'Noted.'), `${name(one)}: ${row.words}`));
        now.append(item(row.words, `${TONES[row.tone]}, ${day(row.at).toLowerCase()} at ${clock(row.at)}. ${row.why}`, ...acts));
      }
      body.append(now);
    }
    const kinds = [['reminder', 'Reminders', (row) => row.when.charAt(0).toUpperCase() + row.when.slice(1), 'None yet. Try: keep reminding me about the next build'],
      ['watch', 'Watching', (row) => row.stands, 'Nothing yet. Try: keep an eye on the new website'],
      ['goal', 'Goals', () => 'News about this comes first', 'None yet. Try: my goal is to post every day']];
    for (const [kind, title, about, none] of kinds) {
      const box = section(title);
      const rows = view.items.filter((row) => row.type === kind);
      for (const row of rows) box.append(item(row.text, about(row), button('link', 'Remove', () => act('remove', { id: row.id }, `Removed: ${row.text}`), `Remove ${row.text}`)));
      if (!rows.length) box.append(el('p', 'lead', none));
      body.append(box);
    }
    const reads = section('Where news comes from');
    reads.append(view.reads.length ? facts(view.reads.map((row) => [row.from, `On ${row.computer}`]))
      : el('p', 'lead', 'No program has connected yet. Reminders work without one. Chaser needs one to know how your work is going.'));
    body.append(reads);
    const share = section('Your other computers');
    if (view.sharing.on) {
      share.append(item(view.sharing.others.length ? `Shared with ${view.sharing.others.join(', ')}` : 'Waiting for another computer to join', `${view.sharing.there ? 'Through' : 'Away just now. Kept here until it\'s back:'} ${view.sharing.folder}`, sure('Stop sharing', 'Press again', () => act('share', { folder: '' }, 'Stopped. Everything is kept on this computer.'))));
    } else {
      share.append(el('p', 'lead', 'Choose a folder your computers already share. Anything you set or finish on one is then the same on all of them.'));
      const where = el('form', 'field');
      const folder = el('input');
      folder.type = 'text';
      folder.placeholder = 'The shared folder, such as C:\\Shared\\Chaser';
      folder.setAttribute('aria-label', 'The shared folder');
      const use = button('main', 'Share', () => {});
      use.type = 'submit';
      where.append(folder, use);
      where.addEventListener('submit', (event) => { event.preventDefault(); if (folder.value.trim()) act('share', { folder: folder.value.trim() }, 'Shared.'); });
      share.append(where);
    }
    body.append(share);
  }

  const VIEWS = { memory, activity, permissions, schedules, mind: () => mind() };

  // --- The right side of the full view: what this task is using. ---

  // Under their topics, so you can see which part of what it knows a task drew on.
  function usedMemories() {
    const used = (session && session.memories) || [];
    if (session && session.private) return [el('h3', 'rail-title memory-title', 'Private'), el('p', 'rail-quiet', 'This task uses none of your memories and keeps nothing.')];
    if (!used.length) return [];
    const under = new Map();
    for (const row of used) {
      const known = names.get(row.id) || { topic: '…', text: '' };
      if (!under.has(known.topic)) under.set(known.topic, []);
      under.get(known.topic).push([row, known]);
    }
    return [el('h3', 'rail-title memory-title', 'Remembering'), ...[...under].map(([topic, rows]) => {
      const mine = rows[0][0].id === ABOUT;
      const node = button('used', '', () => (mine ? hud.settings('you') : open('memory', { openMemory: rows[0][0].id })));
      node.append(el('b', '', topic), ...rows.map(([, known]) => el('span', '', known.text)), el('small', '', rows[0][0].why));
      return node;
    })];
  }

  const ABOUT = 'about-you';
  const names = new Map([[ABOUT, { topic: 'About you', text: 'What you told Chaser about yourself' }]]);  // memory id to its words, fetched only when a task uses it

  async function learnNames() {
    const missing = ((session && session.memories) || []).filter((row) => !names.has(row.id));
    if (!missing.length) return false;
    await Promise.all(missing.map((row) => hud.api(`/v1/agent/memory/${encodeURIComponent(row.id)}`).then((value) => names.set(row.id, { topic: value.topic, text: value.text }), () => names.set(row.id, { topic: 'Deleted since', text: 'A memory you\'ve since deleted' }))));
    return true;
  }

  // --- Ideas for what to do next, on the empty page. ---

  function said3(title, ...lines) {
    const node = el('span');
    node.append(el('b', '', title), ...lines.filter(Boolean).map((words) => el('span', '', words)));
    return node;
  }

  async function ideas(examples) {
    const { suggestions } = await hud.api('/v1/agent/suggestions').catch(() => ({ suggestions: [] }));
    const rows = suggestions.map((row) => {
      const node = el('div', 'idea');
      const go = button('', '', () => {
        if (row.kind === 'open') hud.select(row.session);
        else if (row.kind === 'schedule') open('schedules', { plan: { message: row.message, when: row.when } });
        else hud.fill(row.message);
      });
      go.append(window.chaserLook.icon({ open: 'back', schedule: 'clock' }[row.kind] || 'spark'), said3(row.title, row.text, row.why));
      node.append(go, button('away', '', () => { node.remove(); hud.api('/v1/agent/suggestions/hide', { key: row.key }).catch(() => {}); }, 'Don\'t suggest this again', 'close'));
      return node;
    });
    for (const example of (examples || []).slice(0, Math.max(0, 3 - rows.length))) {
      const node = el('div', 'idea');
      const go = button('', '', () => hud.fill(example));
      go.append(window.chaserLook.icon('spark'), said3(example));
      node.append(go);
      rows.push(node);
    }
    $('ideas').replaceChildren(...rows);
  }

  // --- An answer's own formatting, built as elements: never as markup, so nothing in it can run. ---

  const INLINE = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>"')\]]*[^\s<>"')\].,;:!?])/g;

  function inline(node, text) {
    let at = 0;
    for (const match of text.matchAll(INLINE)) {
      if (match.index > at) node.append(text.slice(at, match.index));
      at = match.index + match[0].length;
      if (match[1]) node.append(el('code', '', match[1]));
      else if (match[2]) node.append(el('strong', '', match[2]));
      else {
        const url = match[4] || match[5];
        const link = el('a', '', match[3] || url.replace(/^https?:\/\/(www\.)?/, '').replace(/\/$/, ''));
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.title = url;
        node.append(link);
        // Words can claim to go anywhere. Say where a link really goes.
        const host = (() => { try { return new URL(url).host.replace(/^www\./, ''); } catch (_) { return ''; } })();
        if (match[3] && host && !match[3].toLowerCase().includes(host)) node.append(el('span', 'host', ` (${host})`));
      }
    }
    node.append(text.slice(at));
    return node;
  }

  function rich(text, className) {
    const box = el('div', className);
    let list = null;
    let words = [];
    let code = null;
    const flush = () => { if (words.length) box.append(inline(el('p'), words.join('\n'))); words = []; };
    for (const line of String(text).split('\n')) {
      if (/^\s*```/.test(line)) {
        flush(); list = null;
        if (code) { box.append(el('pre', '', code.join('\n'))); code = null; } else code = [];
        continue;
      }
      if (code) { code.push(line); continue; }
      const head = line.match(/^#{1,5}\s+(.+)$/);
      const bullet = line.match(/^\s*(?:[-*•]|(\d{1,3})[.)])\s+(.+)$/);
      if (head) { flush(); list = null; box.append(inline(el('h3'), head[1])); } else if (bullet) {
        flush();
        const tag = bullet[1] ? 'OL' : 'UL';
        if (!list || list.tagName !== tag) { list = el(tag.toLowerCase()); if (bullet[1]) list.start = Number(bullet[1]); box.append(list); }
        list.append(inline(el('li'), bullet[2]));
      } else if (!line.trim()) { flush(); list = null; } else if (list && /^\s{2,}/.test(line)) { inline(list.lastChild, ` ${line.trim()}`); } else { list = null; words.push(line); }
    }
    flush();
    if (code) box.append(el('pre', '', code.join('\n')));
    return box;
  }

  window.chaserPanel = {
    el, visible, button, rich, day, clock, oneOf, toggle, item, sure, facts, section, frame, plural, tell, usedMemories, ideas, open, memorySettings,
    shown: () => shown,
    hud: () => hud,
    add(name, view) { VIEWS[name] = view; },  // a page kept in a file of its own
    // The task on screen changed. Says whether the right side needs drawing again.
    session(value) { session = value; return learnNames().catch(() => false); },
    begin(controls) {
      hud = controls;
      for (const link of $('menu').querySelectorAll('[data-view]')) link.addEventListener('click', () => { hud.home(); open(link.dataset.view, { topic: '', session: '' }); });
      hud.api('/v1/agent/memory').then(count).catch(() => {});
    },
    recount: () => hud.api('/v1/agent/memory').then(count).catch(() => {}),
  };
})();
