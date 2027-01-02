// Catch up: what finished, failed or needed you while you weren't looking, whichever agent did it and on whichever computer.
// A few lines on the start page after time away, and a page with all of it. Worked out by the service with no AI: see catch_up.py.
// Loaded after working.js, whose page and helpers it shares. Other programs' words are shown as text and nothing else.
(() => {
  const $ = (id) => document.getElementById(id);
  const panel = window.chaserPanel;
  const { el, button, section, frame, tell } = panel;
  const api = (...rest) => panel.hud().api(...rest);
  const HEAD = { needs: 'Needs you', failed: 'Failed', finished: 'Finished', asked: 'Asked you something' };
  const ORDER = ['needs', 'failed', 'finished', 'asked'];
  const TIMES = [['', 'Since last time'], ['today', 'Today'], ['yesterday', 'Yesterday'], ['this week', 'This week']];
  const WHY = { closed: 'It had been closed.', restarted: 'This computer had restarted.', 'cut off': 'It was cut off, and nothing brought it back sooner.' };
  const AGAIN_MS = 60000;
  const SVG = 'http://www.w3.org/2000/svg';
  let when = '';
  let told = 0;

  const two = (count) => String(count).padStart(2, '0');
  const clock = (at) => { const day = new Date(at * 1000); return `${two(day.getHours())}:${two(day.getMinutes())}`; };
  const sameDay = (one, other) => new Date(one * 1000).toDateString() === new Date(other * 1000).toDateString();
  const day = (at, now) => (sameDay(at, now) ? '' : sameDay(at, now - 86400) ? 'yesterday' : new Date(at * 1000).toLocaleDateString('en-GB', now - at < 6 * 86400 ? { weekday: 'long' } : { day: 'numeric', month: 'short' }));
  const moment = (at, now) => [clock(at), day(at, now)].filter(Boolean).join(' ');

  function length(seconds) {
    const minutes = Math.max(1, Math.round(seconds / 60));
    if (minutes < 60) return `${minutes} min`;
    if (minutes < 1440) return `${Math.floor(minutes / 60)} h${minutes % 60 && minutes < 600 ? ` ${minutes % 60} min` : ''}`;
    return `${Math.round(minutes / 1440)} d`;
  }

  // --- On the start page, after time away. ---

  function line(one, now) {
    const row = el('div', 'caught-line');
    row.dataset.state = one.state;
    row.append(el('i', 'mark'), el('b', '', one.title), el('small', '', [HEAD[one.state].toLowerCase(), one.computer].filter(Boolean).join(' on ')));
    row.title = `${HEAD[one.state]}, ${moment(one.at, now)}`;
    return row;
  }

  // Drawn again only when it says something new: a press begins by telling Chaser you're here, and the button under it must still be there when it ends.
  let drawn = '';
  function card(story) {
    const box = $('caught-up');
    const ago = `Since you last looked, ${length(story.now - story.left)} ago`;
    const says = JSON.stringify([story.waiting, story.words, story.left, story.lines.map((one) => [one.task, one.state, one.at, one.title])]);
    if (says === drawn && box.firstChild) { box.firstChild.textContent = ago; box.hidden = false; return; }
    drawn = says;
    if (!story.waiting) { box.hidden = true; box.replaceChildren(); return; }
    const urgent = story.lines.filter((one) => one.state !== 'asked').sort((one, other) => ORDER.indexOf(one.state) - ORDER.indexOf(other.state) || other.at - one.at);
    const acts = el('div', 'acts');
    acts.append(button('control', 'See everything', () => panel.open('catchup', {})), button('link', 'Got it', () => { box.hidden = true; box.replaceChildren(); api('/v1/agent/catch-up/done', {}).catch(() => {}); }));
    box.replaceChildren(el('p', 'caught-when', ago), el('h3', '', story.words), ...urgent.slice(0, 3).map((one) => line(one, story.now)), acts);
    box.hidden = false;
  }

  const refresh = () => (panel.hud() ? api('/v1/agent/catch-up').then(card).catch(() => {}) : Promise.resolve());

  // Only using Chaser counts as being here: a window that's simply open isn't somebody looking at it.
  function here() {
    if (!panel.hud() || Date.now() - told < AGAIN_MS) return;
    told = Date.now();
    api('/v1/agent/catch-up/here', {}).then(refresh).catch(() => {});
  }

  // --- The page. ---

  async function page() {
    const story = await api(`/v1/agent/catch-up${when ? `?when=${encodeURIComponent(when)}` : ''}`);
    if (panel.shown() !== 'catchup') return;
    const body = frame('Catch up');
    const note = el('p', 'said-so');
    note.setAttribute('role', 'status');
    const times = el('div', 'times');
    times.setAttribute('role', 'group');
    times.setAttribute('aria-label', 'Which time');
    for (const [value, name] of TIMES) {
      const pick = button('time', !value && !story.left && !when ? 'The last day' : name, () => { when = value; page().catch((error) => tell(note, error.message, true)); });
      pick.setAttribute('aria-pressed', String(value === when));
      times.append(pick);
    }
    body.append(times, note, el('p', 'caught-words', story.words));
    if (story.lines.length || story.off.length) body.append(chart(story));
    for (const state of ORDER) {
      const rows = story.lines.filter((one) => one.state === state);
      if (!rows.length) continue;
      const box = section(HEAD[state], state === 'asked' ? 'Answered since, or no longer waiting' : String(rows.length), 'crew');
      box.append(...rows.map((one) => row(one, story.now)));
      body.append(box);
    }
    const off = story.off.filter((one) => one.to - one.from > 0);
    if (off.length) {
      const box = section('When Chaser was off', 'Anything that ended then may be missing', 'crew');
      box.append(...off.map((one) => plain(`${moment(one.from, story.now)} to ${moment(one.to, story.now)}`, `${length(one.to - one.from)}. ${WHY[one.why] || ''}`)));
      body.append(box);
    }
    if (story.more) body.append(el('p', 'quiet', `And ${story.more} more.`));
    if (!story.sharing && story.computers.length < 2) body.append(el('p', 'quiet caught-hint', 'Use Chaser on two computers? Share a folder between them in Keep in mind, and each can catch you up on both.'));
  }

  const plain = (title, words) => { const node = el('div', 'place wide'); node.append(el('b', '', title), el('span', '', words)); return node; };

  function row(one, now) {
    const node = el('div', 'task caught-row');
    node.dataset.state = one.state;
    node.id = `caught-${one.task}`;
    const go = one.session ? () => { panel.open(''); panel.hud().select(one.session); } : null;
    const head = go ? button('task-head', '', go) : el(one.link ? 'a' : 'div', 'task-head');
    if (!go && one.link) { head.href = one.link; head.target = '_blank'; head.rel = 'noopener'; }
    const facts = [one.computer ? `${one.label} on ${one.computer}` : one.label, one.times > 1 ? `${one.times} times` : '', one.took >= 60 ? `worked ${length(one.took)}` : '', one.again ? 'working again' : ''].filter(Boolean).join(', ');
    const words = el('span', 'caught-what');
    words.append(el('b', '', one.title), el('span', '', facts));
    head.append(el('i', 'mark'), words, el('small', '', moment(one.at, now)));
    node.append(head);
    return node;
  }

  // --- When it happened: one lane for each computer, a mark for each ending, and a break wherever Chaser was off. ---

  const shape = (name, facts) => { const node = document.createElementNS(SVG, name); for (const [key, value] of Object.entries(facts)) node.setAttribute(key, String(value)); return node; };
  const MARKS = {  // a shape each, so colour is never the only thing that says which
    finished: (x, y) => shape('circle', { cx: x, cy: y, r: 5 }),
    failed: (x, y) => shape('path', { d: `M${x - 4.5} ${y - 4.5}l9 9m0-9l-9 9` }),
    needs: (x, y) => shape('path', { d: `M${x} ${y - 6.5}l6 11h-12z` }),
    asked: (x, y) => shape('circle', { cx: x, cy: y, r: 4 }),
  };

  function chart(story) {
    const box = el('figure', 'caught-chart');
    const lanes = story.computers.length ? story.computers : [{ name: '', here: true }];
    const TOP = 6;
    const LANE = 38;
    const LEFT = lanes.length > 1 ? 118 : 4;
    const wide = Math.max(300, Math.min(1080, ($('view').clientWidth || 720) - 2 * (parseFloat(getComputedStyle($('view').querySelector('.view-body')).paddingLeft) || 20) - 12));
    const high = TOP + lanes.length * LANE + 26;
    const span = Math.max(600, story.until - story.since);
    const x = (at) => LEFT + 10 + ((at - story.since) / span) * (wide - LEFT - 24);
    const art = shape('svg', { viewBox: `0 0 ${wide} ${high}`, width: wide, height: high, role: 'img', 'aria-label': `When each task ended. ${story.words} Every one is listed below.` });
    const step = [900, 1800, 3600, 7200, 14400, 21600, 43200, 86400, 172800].find((one) => span / one <= Math.max(3, wide / 110)) || 604800;
    const shift = new Date(story.since * 1000).getTimezoneOffset() * 60;
    for (let at = Math.ceil((story.since - shift) / step) * step + shift; at < story.until; at += step) {
      art.append(shape('line', { class: 'grid', x1: x(at), x2: x(at), y1: TOP, y2: TOP + lanes.length * LANE }));
      const name = shape('text', { class: 'tick', x: x(at), y: high - 7, 'text-anchor': x(at) > wide - 30 ? 'end' : 'middle' });
      name.textContent = step >= 86400 ? new Date(at * 1000).toLocaleDateString('en-GB', { weekday: 'short' }) : clock(at);
      art.append(name);
    }
    const tip = el('div', 'caught-tip');
    tip.hidden = true;
    lanes.forEach((lane, index) => {
      const y = TOP + index * LANE + LANE / 2;
      if (lanes.length > 1) {
        const name = shape('text', { class: 'lane', x: 0, y: y + 4.5 });
        name.textContent = lane.here ? 'This computer' : lane.name.slice(0, 15);
        art.append(name);
      }
      let from = story.since;
      for (const gap of lane.here ? story.off : []) {
        art.append(shape('line', { class: 'on', x1: x(from), x2: Math.max(x(from), x(gap.from) - 3), y1: y, y2: y }), shape('line', { class: 'off', x1: x(gap.from), x2: x(gap.to), y1: y, y2: y }));
        from = gap.to;
      }
      art.append(shape('line', { class: 'on', x1: x(from) + (from > story.since ? 3 : 0), x2: x(story.until), y1: y, y2: y }));
      for (const one of story.lines.filter((row) => (lane.here ? !row.computer : row.computer === lane.name)).reverse()) {
        const at = x(Math.max(story.since, one.at));
        const mark = shape('g', { class: 'ending', 'data-state': one.state, tabindex: 0, role: 'button', 'aria-label': `${one.title}, ${HEAD[one.state]}, ${moment(one.at, story.now)}` });
        mark.append(shape('rect', { class: 'reach', x: at - 11, y: y - 15, width: 22, height: 30 }), MARKS[one.state](at, y));
        const show = () => {
          tip.replaceChildren(el('b', '', one.title), el('span', '', `${HEAD[one.state]}, ${moment(one.at, story.now)}. ${one.label}${one.computer ? ` on ${one.computer}` : ''}`));
          tip.hidden = false;
          tip.style.left = `${Math.max(0, Math.min(wide - tip.offsetWidth, at - tip.offsetWidth / 2))}px`;
          tip.style.top = `${y - tip.offsetHeight - 14}px`;
        };
        const hide = () => { tip.hidden = true; };
        const find = () => { const found = $(`caught-${one.task}`); if (found) { found.scrollIntoView({ block: 'center', behavior: 'smooth' }); found.classList.add('found-it'); setTimeout(() => found.classList.remove('found-it'), 1600); } };
        mark.addEventListener('pointerenter', show);
        mark.addEventListener('pointerleave', hide);
        mark.addEventListener('focus', show);
        mark.addEventListener('blur', hide);
        mark.addEventListener('click', find);
        mark.addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); find(); } });
        art.append(mark);
      }
    });
    const key = el('figcaption', 'caught-key');
    for (const state of ORDER.filter((name) => story.counts[name])) {
      const sample = shape('svg', { viewBox: '0 0 16 16', width: 16, height: 16, 'aria-hidden': 'true' });
      const mark = shape('g', { class: 'ending', 'data-state': state });
      mark.append(MARKS[state](8, 8));
      sample.append(mark);
      const name = el('span', '');
      name.append(sample, document.createTextNode(HEAD[state]));
      key.append(name);
    }
    if (story.off.length) { const name = el('span', 'was-off'); name.append(el('i'), document.createTextNode('Chaser was off')); key.append(name); }
    box.append(art, tip, key);
    return box;
  }

  panel.add('catchup', page);
  panel.catchUp = (asked) => { when = TIMES.some(([value]) => value === asked) ? asked : asked || ''; panel.open('catchup', {}); };
  panel.caughtUp = () => {
    refresh();
    setInterval(() => { if (!document.hidden) refresh(); }, AGAIN_MS);
    for (const kind of ['pointerdown', 'keydown']) document.addEventListener(kind, here, { passive: true, capture: true });
  };
})();
