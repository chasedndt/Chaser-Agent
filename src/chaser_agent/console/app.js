// The conversation, and everything the other parts share: the token, the task on screen and Settings.
// It reads the bearer token from its URL fragment, keeps it for this tab only and removes it from the address bar.
// Everything it shows comes from the task's own event log. See docs/01_Product/Chaser-Agent-HUD.md.
(() => {
  const $ = (id) => document.getElementById(id);
  const overlay = window.chaserOverlay;  // levels, the shared waiting list and the full view: overlay.js
  const panel = window.chaserPanel;  // memory, activity, permissions and schedules: panel.js
  const voice = window.chaserVoice;  // talking and listening: voice.js
  const point = window.chaserPoint;  // what Chaser is pointed at, and what became of what you sent it: point.js
  const look = window.chaserLook;  // the theme, the stage Chaser stands on and the side panels: look.js
  const { el, visible, button, rich, item, toggle, oneOf } = panel;
  const TOKEN_KEY = 'chaser-agent-token';
  const COLLAPSED = { width: 440, height: 76 };
  const EXPANDED = { width: 440, height: 640 };
  const VIEWING = { width: 1000, height: 820 };
  const STALE_PLAN_STEPS = 8;
  const FOLD_OVER = 3;
  const CORNER_SLACK = 8;
  const SIZE_SLACK = 4;
  const SHOWN_CHARS = 800;
  const TONE = {
    queued: 'live', reasoning: 'live', running_tool: 'live', awaiting_human: 'human', awaiting_approval: 'human',
    finished: 'done', failed: 'blocked', budget_stopped: 'blocked', interrupted: 'blocked', cancelled: 'idle',
  };
  const STATUS_TEXT = {
    queued: 'Starting', reasoning: 'Thinking', running_tool: 'Working', awaiting_human: 'Has a question',
    awaiting_approval: 'Needs your yes', finished: 'Finished', failed: 'Stopped', cancelled: 'Stopped by you',
    budget_stopped: 'Reached its limit', interrupted: 'Interrupted',
  };
  const ACTIVE = new Set(['queued', 'reasoning', 'running_tool']);
  const TOOL_TEXT = {
    chaseos_open_loops: 'Checked what\'s waiting on you', graph_search: 'Searched the knowledge graph', graph_node: 'Read a graph record', graph_source_segments: 'Read a source from the graph',
    library_search: 'Searched the library', read_document: 'Read a document', web_fetch: 'Read a public page',
    workspace_write: 'Saved a working file', workspace_read: 'Opened a working file', workspace_list: 'Listed working files',
    recall_output: 'Read an earlier result again', update_plan: 'Updated the plan', memory_search: 'Looked through your memories', memory_propose: 'Suggested a memory',
    mail_accounts: 'Checked mail identities', mail_outbox: 'Checked the outbox', mail_search: 'Searched mail', mail_read: 'Read an email', mail_create_draft: 'Prepared a mail draft, not sent',
    graph_record: 'Recorded this in the knowledge graph',
    // A pack's own tools show the description the pack registered with them; none are named here.
  };

  // Rows say what happened. A request hasn't happened yet.
  const ASK_TEXT = { graph_record: 'Record this in the knowledge graph', mail_create_draft: 'Prepare this mail draft', memory_propose: 'Suggest this memory' };

  const hud = $('hud');
  const emptyState = $('empty');
  const [helloLine, heroState] = [$('hello'), $('hero-state')];  // inside it too
  const welcome = $('welcome');  // inside it, so not on the page while a task is open
  let token = '';
  let current = null;
  let shownSession = null;
  let seen = 0;
  let open = false;
  let lastMotion = '';
  let lastThought = '';
  let lastStatus = '';
  let nowLine = '';
  let steps = new Map();
  let group = null;  // the rows of the turn on screen, folded away once there's an answer
  let made = new Set();  // files this turn made, and sites it used
  let visited = new Set();
  let effects = {};
  let examples = [];
  let sized = '';
  let corner = null;
  let polling = false;
  let firstMessage = null;
  let stepsSincePlan = 0;
  let turnSteps = 0;
  let turnStartedAt = null;
  let startedAt = null;
  let endedAt = null;

  function readToken() {
    const match = location.hash.match(/token=([0-9a-f]{64})/);
    if (match) {
      try { sessionStorage.setItem(TOKEN_KEY, match[1]); } catch (_) { /* Private mode keeps it in memory only. */ }
      history.replaceState(null, '', location.pathname);
      return match[1];
    }
    try { return sessionStorage.getItem(TOKEN_KEY) || ''; } catch (_) { return ''; }
  }

  async function ask(path, body) {
    const options = { headers: { Authorization: `Bearer ${token}` } };
    if (body !== undefined) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      throw Object.assign(new Error((detail.error && detail.error.message) || `Request failed (${response.status})`), { code: detail.error && detail.error.code });
    }
    return response;
  }

  const api = (path, body) => ask(path, body).then((response) => response.json());

  function report(error) { $('notice').textContent = error.message; }

  // --- Window size. The bar stays put at the bottom of the screen and the panel opens upward. ---

  function fit(size) {
    if (overlay.sizes()) { overlay.fit(size); return; }  // the overlay program, or a wide window, decides
    const key = `${size.width}x${size.height}`;
    if (key === sized) return;
    if (!window.outerWidth) return;  // A minimized window reports no size. Try again when it's shown.
    sized = key;
    // Already this size, as when first opened. Moving now could undo where the launcher just put it.
    if (Math.abs(window.innerWidth - size.width) <= SIZE_SLACK && Math.abs(window.innerHeight - size.height) <= SIZE_SLACK) return;
    const width = size.width + (window.outerWidth - window.innerWidth);
    const height = size.height + (window.outerHeight - window.innerHeight);
    // Keep the corner where it was. Measuring it afresh each time would creep a few pixels per open,
    // so it only changes when the window is further away than rounding explains: someone moved it.
    const bottom = window.screenY + window.outerHeight;
    const right = window.screenX + window.outerWidth;
    if (!corner || Math.abs(corner.right - right) > CORNER_SLACK || Math.abs(corner.bottom - bottom) > CORNER_SLACK) corner = { right, bottom };
    try {
      window.resizeTo(width, height);
      window.moveTo(Math.max(0, corner.right - width), Math.max(0, corner.bottom - height));
    } catch (_) { /* An ordinary browser tab can't be resized, and the layout still works there. */ }
  }

  function setOpen(value) {
    open = value;
    hud.classList.toggle('open', open);
    $('panel').hidden = !open;
    $('toggle').setAttribute('aria-expanded', String(open));
    $('drawer').hidden = true;
    overlay.menu(false);
    if (!open) closeSettings();
    overlay.opened(open);
    fit(open ? EXPANDED : COLLAPSED);
    if (open) requestAnimationFrame(() => { const box = $('activity'); box.scrollTop = box.scrollHeight; });
  }

  // --- Character and state. ---

  function setMotion(name) {
    lastMotion = name;
    overlay.face((over && over.motion) || name);
  }

  // Which page is showing, so the layout and the stage can follow: the start page, a task, or one of the other places.
  function page() {
    document.body.dataset.page = panel.shown() || !$('settings').hidden ? 'view' : current ? 'task' : 'home';
    overlay.stand();
  }

  function hello() {
    const hour = new Date().getHours();
    const name = (about && about.call) || (setup && setup.reviewer ? setup.reviewer.split(' ')[0] : '');
    helloLine.textContent = `${hour < 5 ? 'Still up' : hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening'}${name ? `, ${name}` : ''}`;
    $('initial').textContent = (name || '?').charAt(0).toUpperCase();
    $('profile-name').textContent = name || 'Add your name';
  }

  function clock(start, end) {
    const seconds = Math.max(0, Math.round(((end ? Date.parse(end) : Date.now()) - Date.parse(start)) / 1000));
    if (Number.isNaN(seconds)) return '';
    const minutes = Math.floor(seconds / 60);
    return minutes >= 60 ? `${Math.floor(minutes / 60)}h ${minutes % 60}m` : `${minutes}:${String(seconds % 60).padStart(2, '0')}`;
  }

  // The line at the top says one thing at a time. While you're talking, that's what it shows.
  const top = { state: 'Connecting', now: '', tone: 'idle', meta: '' };
  let over = null;

  function drawTop() {
    const line = over || top;
    hud.dataset.tone = line.tone;
    $('state-text').textContent = line.state;
    $('now').textContent = line.now;
    $('now').title = line.now;
    $('meta').textContent = over ? over.hint || '' : top.meta;
    overlay.says(line.state, over ? line.now : top.meta, line.doing || { live: 'working', human: 'needs', blocked: 'blocked', done: 'done' }[line.tone] || 'idle');
    heroState.replaceChildren(el('b', '', line.state), document.createTextNode(line.now ? `  ${line.now}` : ''));
    $('meta').title = over ? '' : top.meta;
  }

  function setTop(change) { Object.assign(top, change); drawTop(); }

  function setNow(text) { nowLine = text; setTop({ now: text }); }

  // --- What happened. Each row can be opened to see why, what it asked for and what came back. ---

  function summarise(args) {
    if (!args) return '';
    const value = args.query || args.q || args.url || args.reference || args.path || args.document_path || args.name || args.title || args.subject || args.source || args.statement || '';
    if (typeof value !== 'string') return '';
    return value.replace(/^https:\/\/(www\.)?/, '');
  }

  function markFor(tool, status) {
    if (status === 'denied') return 'refused';
    if (status && status !== 'ok') return 'failed';
    if (!status) return 'run';
    if (/^memory_/.test(tool)) return 'memory';
    if (/draft/.test(tool)) return 'draft';
    return (effects[tool] || 'read_only') === 'read_only' ? 'read' : 'save';
  }

  function append(node, where) {
    const box = $('activity');
    const near = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
    (where || box).append(node);
    if (near) box.scrollTop = box.scrollHeight;
    return node;
  }

  function addRow(node) {
    if (!group) group = append(el('div', 'steps'));
    return append(node, group);
  }

  function row(mark, text, small, className) {
    const node = el(className ? 'button' : 'div', `row${className ? ` ${className}` : ''}`);
    if (className) node.type = 'button';
    node.append(el('span', `mark ${mark}`), el('span', 'what', text), el('small', '', small || ''));
    return node;
  }

  // Once there's an answer, the steps that led to it fold into one line. Nothing is lost: press it to see them.
  function fold(box) {
    if (box.querySelectorAll('.row').length <= FOLD_OVER) return;
    const count = box.querySelectorAll('.row.step').length;
    const refused = box.querySelectorAll('.mark.refused').length;
    const failed = box.querySelectorAll('.mark.failed').length;
    const words = [stepCount(count), turnStartedAt || startedAt ? clock(turnStartedAt || startedAt, endedAt || new Date().toISOString()) : '', refused && `${refused} refused`, failed && `${failed} didn't work`].filter(Boolean).join(', ');
    const node = button('fold', words, () => { const folded = box.classList.toggle('folded'); node.setAttribute('aria-expanded', String(!folded)); });
    node.setAttribute('aria-expanded', 'false');
    box.prepend(node);
    box.classList.add('folded');
  }

  // A page or notice is mostly one long text field. Shown as JSON, its line breaks would all be \n.
  function readableOutput(text) {
    try {
      const value = JSON.parse(text);
      if (value && typeof value.text === 'string') {
        const { text: body, ...rest } = value;
        return `${body}\n\n${JSON.stringify(rest, null, 1)}`;
      }
      return JSON.stringify(value, null, 1);
    } catch (_) {
      return text;
    }
  }

  function inspect(node, data, thought) {
    const next = node.nextElementSibling;
    if (next && next.classList.contains('inspect')) {
      next.remove();
      node.setAttribute('aria-expanded', 'false');
      return;
    }
    node.setAttribute('aria-expanded', 'true');
    const box = el('div', 'inspect');
    if (node.dataset.kind === 'file' && data.args && node.querySelector('.mark.save')) box.append(button('link', 'Open the file', () => openFile(data.args.name)));
    if (thought) box.append(el('h4', '', 'Why'), el('p', '', thought));
    if (data.site && data.args && data.args.url) box.append(el('h4', '', 'Address'), el('p', '', data.args.url));
    if (data.covered_by) box.append(el('h4', '', 'Allowed by'), el('p', '', data.covered_by));
    if (data.args && Object.keys(data.args).length) box.append(el('h4', '', 'What it asked for'), el('pre', '', JSON.stringify(data.args, null, 1)));
    const result = el('pre', '', 'Loading…');
    box.append(el('h4', '', 'What came back'), result);
    node.after(box);
    api(`/v1/agent/sessions/${current}/outputs/${data.call_id}`).then((value) => {
      result.textContent = readableOutput(value.text) + (value.total_chars > value.text.length ? `\n…${value.total_chars - value.text.length} more characters` : '');
    }).catch(() => { result.textContent = 'Nothing was recorded for this step.'; });
  }

  function addStep(data) {
    const label = data.words || TOOL_TEXT[data.tool] || data.tool;
    const detail = data.words ? '' : summarise(data.args);
    const node = row('drawn run', label, '', 'step');
    const kind = kindOf(data.tool, data.site);
    node.querySelector('.mark').append(look.icon(kind));
    node.dataset.kind = kind;
    node.setAttribute('aria-expanded', 'false');
    if (detail) node.querySelector('.what').append(document.createTextNode(' '), el('em', '', detail));
    const thought = lastThought;
    node.addEventListener('click', () => inspect(node, data, thought));
    addRow(node);
    steps.set(data.call_id, { node, tool: data.tool, site: data.site, file: kind === 'file' ? data.args && data.args.name : '', reference: data.args && data.args.reference });
    return detail ? `${label}: ${detail}` : label;
  }

  // What kind of thing a step was, for its icon: a website, a file it made, something it read, a memory, or an action.
  function kindOf(tool, site) {
    if (site) return 'web';
    if (tool === 'workspace_write') return 'file';
    if (/^memory_/.test(tool)) return 'memory';
    if (/^workspace_|^read_|^recall_/.test(tool)) return 'files';
    return (effects[tool] || 'read_only') === 'read_only' ? 'search' : 'act';
  }

  // A page read without the browser names its site only in the address.
  function siteOf(data) {
    if (data.site || data.tool !== 'web_fetch') return data.site || '';
    try { return new URL(data.args.url).host.replace(/^www\./, ''); } catch (_) { return ''; }
  }

  // Under the answer, and never folded away: what this turn made, where it went, and its receipt.
  function outcome() {
    if (!turnSteps) return;
    const box = el('div', 'outcome');
    const line = (name, words, links) => {
      const node = el('p');
      node.append(look.icon(name), el('span', 'kind', words), ...links);
      box.append(node);
    };
    const task = { session: current, sessionTitle: shownSession ? shownSession.title : 'This task', query: '', group: '' };
    if (made.size) line('file', made.size === 1 ? 'Made a file' : `Made ${made.size} files`, [...made].map((name) => button('link', name, () => openFile(name))));
    if (visited.size) line('web', visited.size === 1 ? 'Used a website' : `Used ${visited.size} websites`, [...visited].map((site) => button('link', site, () => panel.open('activity', { ...task, group: 'site', query: site }))));
    line('activity', 'Everything it did', [button('link', 'See the record', () => panel.open('activity', task))]);
    append(box);
  }

  function finishStep(data) {
    const step = steps.get(data.call_id);
    if (!step) return;
    step.node.querySelector('.mark').className = `mark drawn ${markFor(step.tool, data.status)}`;
    if (step.file && data.status === 'ok') { made.delete(step.file); made.add(step.file); }
    if (step.site && data.status !== 'denied') visited.add(step.site);
    if (data.status === 'unknown') notSure(step, data.call_id, data.check);
    else if (data.status && data.status !== 'ok' && data.status !== 'denied') step.node.querySelector('.what').append(document.createTextNode(' '), el('b', '', 'Didn\'t work'));
    step.node.querySelector('small').textContent = data.seconds >= 1 ? `${Math.round(data.seconds)}s` : '';
    // A record's ID says nothing to a reader, so its title takes the ID's place once it is back. The ID stays in the tooltip.
    const named = step.node.querySelector('em');
    if (data.status === 'ok' && step.reference && named && named.textContent === step.reference) {
      api(`/v1/agent/sessions/${current}/outputs/${data.call_id}`).then((value) => {
        const { title } = JSON.parse(value.text);
        if (title && typeof title === 'string') named.textContent = visible(title);
      }).catch(() => {});
    }
    if (data.injection_signals && data.injection_signals.length) {
      step.node.after(el('div', 'flag', 'This source tried to give instructions. Treated as data and not followed.'));
    }
    if (step.tool === 'memory_propose') panel.recount();
  }

  // Nobody can say whether it happened. It says what to look at, and takes the person's word for what they found.
  function notSure(step, callId, check) {
    if (step.unsure) return;
    step.node.querySelector('.what').append(document.createTextNode(' '), el('b', '', 'Not sure it went'));
    const found = (arrived) => api(`/v1/agent/sessions/${current}/outcomes`, { call_id: callId, arrived, decided_by: myName() }).then(refreshSession).catch(report);
    step.unsure = el('div', 'flag', `${check || 'Look where it would have ended up to see whether it\'s there.'} Chaser won't do it again by itself. `);
    step.unsure.append(button('link', 'It\'s there', () => found(true)), document.createTextNode(' '), button('link', 'It isn\'t there', () => found(false)));
    step.node.after(step.unsure);
  }

  function foundOut(data) {
    const step = steps.get(data.call_id);
    if (step && step.unsure) step.unsure.textContent = `${data.decided_by ? 'You checked' : 'Chaser checked'}: ${data.arrived ? 'it did arrive.' : 'it didn\'t arrive.'}`;
  }

  function refusedRow(text) { addRow(row('refused', text)).querySelector('.what').prepend(el('b', '', 'Refused '), ''); }

  // --- Which model took the work, and why. The guard's choice is on every session's receipt; this says it plainly. ---

  const ROUTE_NAMES = {
    'codex-plan': 'your ChatGPT plan', 'claude-cli': 'your Claude plan', 'hermes-text': 'Hermes on your ChatGPT plan',
    'owner-selected': 'your model picker', 'own-api-key': 'your API key', 'chaseos-cloud': 'ChaseOS Cloud', bridge: 'another program',
  };
  const KIND_NAMES = { plan: 'a personal plan', api_key: 'your API key', local: 'a model on this computer', cloud: 'ChaseOS Cloud', unknown: 'an undeclared route' };
  const WHY = {
    own_plan_own_work: 'your own work, on your own computer',
    plan_not_for_client_work: 'client work never runs on a personal plan',
    claude_plan_interactive_only: 'a Claude plan only takes tasks you type',
    plan_needs_own_machine: 'a plan sign-in stays on your own computer',
    own_api_key: 'your own key, allowed for any job', chaseos_cloud: 'allowed for any job', local_model: 'allowed for any job',
    bridge_owner_work: 'your own work', bridge_owner_only: 'another program only takes your own work', test_route: 'test replies',
    no_route: 'nothing allowed was ready',
  };

  const PLAN_NAMES = { openai: 'your ChatGPT plan', anthropic: 'your Claude plan' };

  function routeName(data) {
    if (data.reasoner === 'owner-selected' && data.kind) {
      const name = data.kind === 'plan' ? (PLAN_NAMES[data.provider] || KIND_NAMES.plan) : (KIND_NAMES[data.kind] || data.kind);
      return `${name}, from your model picker`;
    }
    return ROUTE_NAMES[data.reasoner] || KIND_NAMES[data.kind] || data.reasoner;
  }

  function skipped(data) {
    const rows = (data.passed_over || []).filter((item) => item.reason !== 'not_ready');
    if (!rows.length) return '';
    const names = [...new Set(rows.map((item) => ROUTE_NAMES[item.reasoner] || item.reasoner))];
    return ` Skipped ${names.join(', ')}: ${WHY[rows[0].reason] || rows[0].reason}.`;
  }

  function renderRoute(event) {
    const data = event.data;
    if (event.type === 'route_chosen') {
      overlay.route(`${routeName(data)}${data.model ? `, ${data.model}` : ''}`);
      addRow(row('read', `On ${routeName(data)}: ${WHY[data.reason] || data.reason}.${skipped(data)}`, data.model));
    } else if (event.type === 'route_fallback') {
      const from = data.fallback_from || {};
      overlay.route(`${routeName(data)}${data.model ? `, ${data.model}` : ''}`);
      addRow(row('yes-mark', `${ROUTE_NAMES[from.reasoner] || from.reasoner} ran out of allowance, so ${routeName(data)} took over.`, data.model));
    } else if (event.type === 'route_failed') {
      addRow(row('yes-mark', `${ROUTE_NAMES[data.route] || data.route} didn't answer. Trying again in ${Math.round(data.retry_in)} seconds.`, ''));
    } else if (event.type === 'route_changed') {
      addRow(row('yes-mark', `The route changed during the work. Now on ${routeName(data)}: ${WHY[data.reason] || data.reason}.${skipped(data)}`, data.model));
    } else if (event.type === 'route_refused') {
      refusedRow(`No model route was allowed: ${WHY[data.code] || data.message}.${skipped(data)}`);
    }
  }

  function renderEvent(event) {
    const data = event.data;
    if (event.type === 'tool_started') data.site = siteOf(data);
    overlay.event(event);
    switch (event.type) {
      case 'session_created':
        // The goal line above the list shows the latest message, so one message needs no row of its own.
        firstMessage = data.goal;
        break;
      case 'message':
        turnStartedAt = event.at;
        turnSteps = 0;
        made = new Set();
        visited = new Set();
        endedAt = null;
        if (firstMessage !== null) { $('activity').prepend(el('div', 'said', firstMessage)); firstMessage = null; }
        group = null;
        append(el('div', 'said', data.text));
        break;
      case 'route_chosen':
      case 'route_failed':
      case 'route_fallback':
      case 'route_changed':
      case 'route_refused':
        renderRoute(event);
        break;
      case 'reasoner_reply':
        lastThought = data.thought || '';
        if (lastThought) setNow(lastThought);
        break;
      case 'tool_started':
        // The plan has its own line above the list, so changing it isn't an action worth a row.
        if (data.tool === 'update_plan') {
          stepsSincePlan = 0;
        } else {
          stepsSincePlan += 1;
          turnSteps += 1;
          setNow(addStep(data));
        }
        break;
      case 'tool_finished':
        finishStep(data);
        break;
      case 'interrupted':
        for (const call of data.unfinished || []) {
          const step = steps.get(call.call_id);
          if (step && call.side_effect !== 'read_only' && call.status !== 'ok' && call.status !== 'denied') notSure(step, call.call_id, '');
        }
        break;
      case 'outcome_checked':
      case 'outcome_settled':
        foundOut(data);
        break;
      case 'approval_outdated':
        addRow(row('refused', `Stopped just before acting. ${(data.changed || []).map((one) => `${one.what}: was ${one.was}, now ${one.now}`).join('. ')}`));
        break;
      case 'tool_denied':
        refusedRow(`${TOOL_TEXT[data.tool] || data.tool}: ${data.message}`);
        break;
      case 'reply_rejected':
        refusedRow(`a reply outside the rules (${data.reason}). Nothing ran.`);
        break;
      case 'question_answered':
        group = null;
        append(el('div', 'said', data.text));
        break;
      case 'approval_decided':
        addRow(row('yes-mark', `${data.decision === 'approve' ? 'Yes to that exact request' : 'No to that request'}, ${data.automatic ? data.decided_by : `signed ${data.decided_by || 'local_operator'}`}.`));
        break;
      case 'rule_saved':
        addRow(row('yes-mark', data.rule));
        break;
      case 'turn_finished':
        endedAt = event.at;
        if (group) fold(group);
        group = null;
        if (data.answer) append(rich(data.answer, 'answer'));
        else if (data.error) append(el('div', 'answer failed', data.error));
        if (data.answer && shownSession && shownSession.workflow === 'tidy-memory') append(button('control', 'See what it would change', () => panel.open('memory', { topic: '' })));
        outcome();
        voice.finished(current, data.answer || data.error, event.at);
        break;
      default:
        break;
    }
  }

  // --- A question or approval stays pinned above the input, and opens the panel by itself. ---

  const asks = (pending) => pending.words || ASK_TEXT[pending.tool] || TOOL_TEXT[pending.tool] || pending.description || pending.tool;

  function renderPending(session) {
    const box = $('pending');
    const pending = session.pending;
    if (!pending) {
      box.hidden = true;
      box.replaceChildren();
      box.dataset.id = '';
      return;
    }
    if (box.dataset.id === pending.id) return;
    box.dataset.id = pending.id;
    box.hidden = false;
    box.replaceChildren();
    const body = el('div', 'pending-body');
    const doing = el('div', 'choices');
    if (pending.kind === 'question') {
      body.append(el('h3', '', pending.question));
      for (const option of pending.options || []) doing.append(button('control', option, () => answer(pending.id, option)));
      const input = el('textarea');
      input.rows = 2;
      input.placeholder = 'Your answer';
      input.setAttribute('aria-label', 'Your answer');
      doing.prepend(button('yes', 'Answer', () => input.value.trim() && answer(pending.id, input.value.trim())));
      box.append(body, input, doing);
      return;
    }
    const args = pending.args || {};
    body.append(el('h3', '', `${asks(pending)}?`));
    if (pending.reason) body.append(el('p', 'why', `Chaser asks because: ${pending.reason.charAt(0).toLowerCase()}${pending.reason.slice(1)}.`));
    if (pending.warning) body.append(el('strong', '', pending.warning));
    for (const note of pending.notes || []) body.append(el('p', '', note));
    if (args.title) body.append(el('p', '', args.title));
    if (args.text) body.append(el('blockquote', '', args.text));
    // Everything else that would be sent is on view too, unless the question already says it. A long one says how much is left.
    for (const [name, value] of Object.entries(args)) {
      if (name === 'title' || name === 'text' || (pending.words && typeof value === 'number')) continue;
      const text = typeof value === 'string' ? value : JSON.stringify(value);
      if (asks(pending).includes(text)) continue;
      const rest = text.length - SHOWN_CHARS;
      body.append(el('strong', '', name), el('p', '', rest > 0 ? `${text.slice(0, SHOWN_CHARS)}\n…${rest} more characters. Open the exact request to read them.` : text));
    }
    const exact = el('details');
    exact.append(el('summary', '', 'See the exact request'), el('pre', '', JSON.stringify({ tool: pending.tool, ...args }, null, 1)));
    body.append(exact);
    doing.append(button('yes', 'Yes, do this', () => decide(pending, 'approve')), button('control', 'No', () => decide(pending, 'reject')));
    if (pending.remember) doing.append(button('control', pending.remember, () => decide(pending, 'approve', true)));
    if (/^browser_(?!open)/.test(pending.tool)) doing.append(button('link', 'Show me the page', () => api('/v1/agent/browser/show', { session: current }).catch(report)));
    box.append(body, doing);
  }

  function renderProgress(session) {
    const plan = session.plan || [];
    const box = $('progress');
    // A plan the agent left half-way says nothing once the work has stopped.
    box.hidden = !plan.length || !(ACTIVE.has(session.status) || session.pending);
    if (box.hidden) return;
    const doing = plan.findIndex((step) => step.status === 'active');
    const done = plan.filter((step) => step.status === 'done').length;
    const index = doing >= 0 ? doing : Math.min(done, plan.length - 1);
    if (stepsSincePlan > STALE_PLAN_STEPS) {
      box.replaceChildren(el('b', '', `Plan not updated for ${stepsSincePlan} steps.`), document.createTextNode(`  It last said step ${index + 1} of ${plan.length}.`));
    } else {
      box.replaceChildren(el('b', '', `Step ${index + 1} of ${plan.length}`), document.createTextNode(`  ${plan[index].text}`));
    }
    box.title = plan.map((step, at) => `${at + 1}. ${step.text}`).join('\n');
  }

  const stepCount = (count) => `${count} step${count === 1 ? '' : 's'}`;

  function metaOf(session) {
    // Problems first: if the line is cut short, it's the clock that goes.
    const parts = [];
    if (session.denied_calls) parts.push(`${session.denied_calls} refused`);
    if (session.tool_failures) parts.push(`${session.tool_failures} failed`);
    if (turnSteps) parts.push(stepCount(turnSteps));
    if (startedAt) parts.push(clock(startedAt, endedAt));
    return parts.join(', ');
  }

  async function refreshSession() {
    const id = current;
    if (!id) return;
    const session = await api(`/v1/agent/sessions/${id}`);
    const page = await api(`/v1/agent/sessions/${id}/events?after=${seen}`);
    if (id !== current) return;  // Another session was chosen while this was on its way.
    shownSession = session;
    // Choosing a session refreshes straight away and the timer can land at the same moment, so skip what's already shown.
    for (const event of page.events) {
      if (event.seq <= seen) continue;
      seen = event.seq;
      renderEvent(event);
    }

    const active = ACTIVE.has(session.status);
    startedAt = turnStartedAt || session.created_at;
    endedAt = active || session.pending ? null : session.updated_at;
    // The taskbar is all that's left of a minimized window, so a waiting question shows there.
    document.title = session.pending ? `${STATUS_TEXT[session.status]} · Chaser` : 'Chaser';
    setMotion(session.motion);
    $('goal').hidden = false;
    $('goal').textContent = visible(session.goal);
    $('goal').title = session.goal;
    renderPending(session);
    renderProgress(session);
    $('stop').hidden = !(active || session.pending);
    point.hint(session.pending ? 'Answer in the box above' : 'Tell Chaser what to do next');
    // An outside action nobody can vouch for: the task is over, but it's neither done nor failed until you've looked.
    const doubt = active || session.pending ? null : (session.unsure_calls || []).find((call) => call.state === 'unsure');
    if (doubt) setMotion('uncertain');
    setTop({ tone: doubt ? 'idle' : TONE[session.status] || 'idle', state: doubt ? 'Not sure it went' : STATUS_TEXT[session.status] || session.status, meta: metaOf(session), doing: doubt ? 'unsure' : TONE[session.status] === 'blocked' ? 'failed' : '' });

    if (session.pending) setNow(session.pending.kind === 'question' ? session.pending.question : `${asks(session.pending)}?`);
    else if (doubt) setNow(`${doubt.words.replace(/\.$/, '')}. ${doubt.check}`);
    else if (session.status === 'finished' && session.final_answer) setNow(session.final_answer.replace(/[*_`#]+/g, ''));
    else if (session.error && !active) setNow(session.error);
    else if (session.status === 'reasoning' && lastThought) setNow(lastThought);
    else if (!nowLine) setNow(STATUS_TEXT[session.status] || session.status);

    // Open by itself only when the state changes to something that needs reading.
    if (session.status !== lastStatus) {
      if (!overlay.quiet && (session.pending || session.status === 'finished' || session.status === 'failed' || session.status === 'budget_stopped')) setOpen(true);
      lastStatus = session.status;
      overlay.changed();
    }
    if (page.events.length) refreshFiles().catch(() => {});
    overlay.session(session);
    if (await panel.session(session)) overlay.redraw();
  }

  async function refreshFiles() {
    const { artifacts } = await api(`/v1/agent/sessions/${current}/artifacts`);
    const node = $('files-button');
    node.hidden = !artifacts.length;
    node.textContent = `Files (${artifacts.length})`;
    overlay.files(artifacts);
    return artifacts;
  }

  function showRoute(routes) {
    const box = $('route');
    // The bridge is always there to send to, but it only counts if something is answering it.
    const usable = (routes || []).filter((route) => route.available && route.connected !== false);
    box.hidden = usable.length > 0 || !routes || !routes.length;
    if (box.hidden) return;
    box.textContent = 'Chaser needs an AI to think with. Choose one: your own key, a model on this computer, or ChaseOS Cloud.';
    box.title = routes.map((route) => `${route.label}: ${route.reason || 'not available'}`).join('\n');
  }

  async function refreshStatus() {
    const status = await api('/v1/agent/status');
    effects = Object.fromEntries((status.tools || []).map((item) => [item.tool, item.side_effect]));
    // A pack's own tools bring their own words; the core only knows its built-in ones.
    for (const [tool, words] of Object.entries(status.tool_labels || {})) {
      if (words.done) TOOL_TEXT[tool] = words.done;
      if (words.ask) ASK_TEXT[tool] = words.ask;
    }
    showRoute(status.reasoners && status.reasoners.routes);
    const parent = $('parent');
    if (status.parent) {
      parent.href = status.parent.url;
      parent.textContent = `Open ${status.parent.label}`;
      parent.hidden = false;
    }
    const first = !examples.length && !$('ideas').childElementCount;
    examples = status.examples || [];
    if (first) panel.ideas(examples);
    resting = status.motion;
    drawResting();
    return status;
  }

  // Nothing of Chaser's own is open. Another agent may still be the one that's stuck, so the list decides what this says.
  let resting = 'dormant';
  function drawResting() {
    if (current) return;
    const other = overlay.idle();
    setMotion(other ? other.motion : resting);
    nowLine = '';
    setTop({ tone: other ? other.tone : 'idle', state: other ? other.state : 'Ready', now: other ? other.now : 'Nothing is waiting on you.', meta: '', doing: 'idle' });
  }

  function reset() {
    seen = 0;
    steps = new Map();
    group = null;
    shownSession = null;
    lastThought = '';
    lastStatus = '';
    nowLine = '';
    firstMessage = null;
    stepsSincePlan = turnSteps = 0;
    made = new Set();
    visited = new Set();
    turnStartedAt = null;
    startedAt = endedAt = null;
    $('activity').replaceChildren();
    $('pending').hidden = true;
    $('pending').dataset.id = '';
    $('pending').replaceChildren();
    $('files-button').hidden = true;
    $('notice').textContent = '';
    $('drawer').hidden = true;
    panel.session(null);
    overlay.reset();
  }

  function select(id) {
    current = id;
    reset();
    $('chat').classList.toggle('fresh', !id);
    $('new-work').hidden = !id;
    if (panel.shown()) panel.open('');
    closeSettings();
    setPrivate(false);
    if (!id) $('activity').append(emptyState);
    page();
    if (!id) {
      $('goal').hidden = true;
      $('progress').hidden = true;
      $('stop').hidden = true;
      point.hint('Tell Chaser what to do');
      document.title = 'Chaser';
      hello();
      panel.ideas(examples);
    }
    refreshStatus().catch(report);
    refreshSession().catch(report);
  }

  async function answer(questionId, text) {
    try { await api(`/v1/agent/sessions/${current}/answers`, { question_id: questionId, answer: text }); await refreshSession(); } catch (error) { report(error); }
  }

  // The name from Settings, so the receipt says who asked and who decided. Without one the service records local_operator.
  const myName = () => (setup && setup.reviewer ? `${setup.reviewer} (HUD)` : undefined);

  async function decide(pending, decision, remember) {
    const decidedBy = myName();
    try {
      await api(`/v1/agent/sessions/${current}/approvals`, { approval_id: pending.id, digest: pending.digest, decision, decided_by: decidedBy, remember: remember === true });
      await refreshSession();
    } catch (error) { report(error); }
  }

  // Send words to Chaser and say which task took them. Said aloud while a task runs, they start one alongside it.
  async function tell(text, spoken) {
    $('notice').textContent = '';
    try {
      if (point.direct()) return await point.send(text, spoken);
      const session = current ? await api(`/v1/agent/sessions/${current}`) : null;
      const kept = !(session && session.pending) && !isPrivate() && await keptInMind(text);
      if (kept === 'ask') return null;  // nothing is saved or sent yet: your words are back in the box, with what's missing
      if (kept) {
        point.take(null);  // it's done with, so your next words don't go with what you pointed at
        if (overlay.asking()) overlay.back();
        return 'kept';
      }
      if (current) {
        if (spoken && session.pending && session.pending.kind === 'question') { await answer(session.pending.id, text); return current; }
        if (!(ACTIVE.has(session.status) || session.pending)) {
          await api(`/v1/agent/sessions/${current}/messages`, { message: point.context(overlay.withContext(text)), asked_by: myName() });
          if (overlay.asking()) overlay.back();
          refreshSession().catch(report);
          return current;
        }
        if (!spoken && !overlay.asking()) { $('notice').textContent = 'Chaser is still on this one. Press New task to start another alongside it, or Stop.'; return null; }
      }
      // A person typed or said this, so it's interactive. Who it's for is left to the workflow: client work raises it.
      const started = await api('/v1/agent/sessions', { message: point.context(overlay.withContext(text)), job: { interactive: true }, private: isPrivate(), asked_by: myName() });
      if (overlay.asking()) overlay.back();
      select(started.id);
      return started.id;
    } catch (error) { report(error); return null; }
  }

  // "Remind me", "keep an eye on" and the like are done straight away, typed or spoken, with no AI. Anything else is a task.
  async function keptInMind(text) {
    const said = await api('/v1/agent/watch/say', { text }).catch(() => ({ did: 'not_mine' }));
    if (said.did === 'not_mine') return false;
    if (said.did === 'ask') fill(text, said.words);  // something's missing: your words stay in the box to finish
    else $('notice').textContent = said.words;
    if (said.open === 'catchup') panel.catchUp(said.when);
    if (panel.shown() === 'mind') panel.open('mind');
    return said.did === 'ask' ? 'ask' : true;
  }

  async function send() {
    const box = $('input');
    const text = box.value.trim();
    if (!text || !(await tell(text, false))) return;
    box.value = '';
    grow(box);
  }

  // A private task uses no memory and keeps none. It's chosen before a task starts, and lasts for that task.
  const isPrivate = () => $('private').getAttribute('aria-checked') === 'true';
  function setPrivate(on) {
    const node = $('private');
    node.setAttribute('aria-checked', String(on));
    node.querySelector('span').textContent = on ? 'Private: no memories used or kept' : 'Private';
    node.hidden = Boolean(current);
  }

  function grow(box) { box.style.height = 'auto'; box.style.height = box.value ? `${box.scrollHeight}px` : ''; }

  function fill(text, note) {
    setOpen(true);
    if (panel.shown()) panel.open('');
    closeSettings();
    $('input').value = text;
    grow($('input'));
    $('input').focus();
    if (note) $('notice').textContent = note;
  }

  // --- Settings: the Cloud key, your name, voice, the shortcuts and the checks. The first run walks through them. ---

  const TABS = [['you', 'You', 'person'], ['memory', 'Memory', 'memory'], ['look', 'Look', 'look'], ['key', 'Thinking', 'spark'], ['voice', 'Voice', 'mic'], ['shortcuts', 'Shortcuts', 'keys'], ['checks', 'Checks', 'check'], ['about', 'About', 'info']];
  const GUIDE = ['you', 'memory', 'look', 'key', 'shortcuts'].map((id) => TABS.find((tab) => tab[0] === id));
  const KEY_SOURCE = {
    saved: 'In use. Saved for this Windows account only.',
    environment: 'In use. Given by your vault for this session.',
    none: 'Not added yet.',
  };
  const SHORTCUT_STATE = { held: ['ok', 'On in every app'], free: ['ok', 'Free'], taken: ['warn', 'Taken by another app: pick another'], invalid: ['fail', 'Can\'t be used'], unknown: ['info', 'Not checked here'] };
  const MARK = { ok: '✓', warn: '!', fail: '✗', info: '·' };
  const NAMED_KEYS = { Pause: 'Pause', Home: 'Home', End: 'End', Insert: 'Insert', Delete: 'Delete', PageUp: 'PageUp', PageDown: 'PageDown' };
  let setup = null;
  let settingsTab = 'you';
  let about = null;  // what they typed about themselves
  let guiding = false;
  let capturing = null;
  let removeArmed = false;
  let version = '';

  async function loadSetup() {
    [setup, about] = await Promise.all([api('/v1/agent/setup'), api('/v1/agent/memory/profile').catch(() => null)]);
    welcome.hidden = setup.onboarded;
    hello();
    voice.keys(talkKeys());
    return setup;
  }

  const talkKeys = () => { const found = setup && setup.shortcuts.find((item) => item.name === 'talk'); return found ? found.chord : ''; };

  function openSettings(tab, guide) {
    guiding = Boolean(guide);
    settingsTab = tab || 'you';
    capturing = null;
    removeArmed = false;
    setOpen(true);
    if (panel.shown()) panel.open('');
    $('drawer').hidden = true;
    $('settings').hidden = false;
    page();
    $('settings-button').setAttribute('aria-current', 'page');
    $('menu').querySelector('[data-view="chat"]').removeAttribute('aria-current');
    $('settings-title').textContent = guiding ? 'Set up Chaser' : 'Settings';
    renderSettings();
    loadSetup().then(renderSettings).catch(report);
  }

  function closeSettings() {
    capturing = null;
    voice.practise(null);
    voice.deaf(false);
    overlay.lights(false);
    if ($('settings').hidden) return;
    $('settings').hidden = true;
    page();
    $('settings-button').removeAttribute('aria-current');
    if (!panel.shown()) $('menu').querySelector('[data-view="chat"]').setAttribute('aria-current', 'page');
  }

  function dot(state, text) {
    const node = el('span', `dot ${state}`);
    node.append(el('i', '', MARK[state]), el('span', '', text));
    return node;
  }

  function renderSettings() {
    voice.practise(null);
    voice.deaf(Boolean(capturing));
    overlay.lights(settingsTab === 'shortcuts');
    const tabs = guiding ? GUIDE : TABS;
    $('settings-tabs').replaceChildren(...tabs.map(([id, label, picture]) => {
      const node = button(id === settingsTab ? 'on' : '', label, () => { settingsTab = id; capturing = null; removeArmed = false; renderSettings(); }, '', picture);
      node.setAttribute('role', 'tab');
      node.setAttribute('aria-selected', String(id === settingsTab));
      return node;
    }));
    $('settings-tabs').classList.toggle('steps', guiding);
    const body = $('settings-body');
    body.replaceChildren();
    if (!setup) { body.append(el('p', 'hint', 'Loading…')); return; }
    ({ key: keyTab, you: youTab, memory: memoryTab, look: lookTab, shortcuts: shortcutsTab, checks: checksTab, voice: (box) => voice.settings(box, renderSettings), about: aboutTab })[settingsTab](body);
    if (guiding && settingsTab === GUIDE[GUIDE.length - 1][0]) body.append(aboutChaseOS());
    const foot = $('settings-foot');
    foot.hidden = !guiding;
    if (guiding) {
      const index = tabs.findIndex(([id]) => id === settingsTab);
      const back = button('link', 'Back', () => { settingsTab = tabs[index - 1][0]; renderSettings(); });
      const last = index === tabs.length - 1;
      const next = button('main', last ? 'Finish' : 'Next', async () => {
        if (!last) { settingsTab = tabs[index + 1][0]; renderSettings(); return; }
        try { setup = await api('/v1/agent/setup/profile', { onboarded: true }); } catch (error) { report(error); return; }
        welcome.hidden = true;
        closeSettings();
        $('input').focus();
      });
      foot.replaceChildren(next, ...(index ? [back] : []), el('span', 'grow'), el('small', 'quiet', `${index + 1} of ${tabs.length}`));
    }
  }

  // What Chaser thinks with. The list is the service's own; a key goes in, is checked with its provider, and never comes back.
  let thinking = null;
  let choosing = '';  // the provider whose row is open
  let otherWays = false;  // whether the other providers are unfolded
  let models = null;  // its models, once it has answered and wants one named

  function keyTab(body) {
    body.append(el('p', 'big', 'Power Chaser with ChaseOS Cloud'),
      el('p', 'hint', 'Chaser lives on this computer. ChaseOS Cloud does its thinking: it reads what you asked, plans the steps and writes the answer. One key turns it on, and what Chaser uses comes off your ChaseOS credits.'));
    const now = el('div');
    const list = el('div', 'thinkers');
    body.append(now, list, el('p', 'hint small', 'Keys are encrypted for your Windows account and never shown again.'));
    const draw = () => {
      const chosen = thinking.providers.find((row) => row.id === thinking.chosen);
      now.replaceChildren(chosen ? dot('ok', `Thinking with ${chosen.label}${thinking.model ? `, ${thinking.model}` : ''}`)
        : setup.key.in_use ? dot('ok', `Thinking with ChaseOS Cloud. ${KEY_SOURCE[setup.key.source] || ''}`) : dot('info', 'Nothing chosen yet.'));
      const others = el('details', 'other-ways');
      others.open = otherWays || Boolean(chosen && chosen.id !== 'chaseos-cloud');
      others.addEventListener('toggle', () => { otherWays = others.open; });
      others.append(el('summary', '', 'Other ways to power Chaser'), el('p', 'hint', 'A key you already have, such as OpenAI or Google Gemini, or a model running on this computer.'),
        ...['Bring your own key', 'On this computer', 'Advanced'].flatMap((name) => {
          const rows = thinking.providers.filter((row) => row.group === name);
          return rows.length ? [el('h3', 'rail-title', name), ...rows.map((row) => thinkerRow(row, draw))] : [];
        }));
      list.replaceChildren(...thinking.providers.filter((row) => row.group === 'Recommended').map((row) => thinkerRow(row, draw)), others);
    };
    const load = (how = '') => api(`/v1/agent/setup/thinking${how}`).then((value) => { const first = !thinking; thinking = value; if (first && !value.chosen && !setup.key.in_use) choosing = 'chaseos-cloud'; if (settingsTab === 'key' && (first || !choosing)) draw(); });
    if (thinking) draw(); else now.append(el('p', 'hint', 'Getting the list…'));
    // The list first, so you can choose straight away. Then what's already on this computer, which takes a moment.
    (thinking ? Promise.resolve() : load('?quick=1')).then(() => load()).catch((error) => { now.replaceChildren(el('p', 'result fail', error.message)); });
  }

  function thinkerState(row) {
    if (row.id === thinking.chosen) return ['on', 'In use'];
    if (row.id === 'chaseos-cloud' ? setup.key.saved || setup.key.in_use : row.saved) return ['', 'Key saved'];
    if (row.here) return ['', 'Found here'];
    return row.here === false ? ['off', 'Not found here'] : ['', ''];
  }

  function thinkerRow(row, draw) {
    const box = el('div', `thinker${choosing === row.id ? ' open' : ''}`);
    const [look1, state] = thinkerState(row);
    const head = button('', '', () => { choosing = choosing === row.id ? '' : row.id; models = null; removeArmed = false; draw(); });
    head.setAttribute('aria-expanded', String(choosing === row.id));
    head.append(el('b', '', row.label), el('small', `state ${look1}`, state), el('small', 'blurb', row.blurb.replace(/^Recommended\. /, '')));
    box.append(head);
    if (choosing === row.id) box.append(thinkerForm(row, draw));
    return box;
  }

  function thinkerForm(row, draw) {
    const cloud = row.id === 'chaseos-cloud';
    const saved = cloud ? setup.key.saved || setup.key.in_use : row.saved;
    const form = el('form', 'thinker-form');
    const field = (kind, label, hint) => {
      const input = el('input');
      input.type = kind;
      input.autocomplete = 'off';
      input.spellcheck = false;
      input.placeholder = hint;
      input.setAttribute('aria-label', label);
      form.append(input);
      return input;
    };
    const address = row.asks_address ? field('text', 'Address', 'https://… up to /v1') : null;
    if (address) address.value = thinking.address || '';
    const key = row.needs_key && !models ? field('password', `${row.label} key`, saved ? 'Paste a new key to replace the saved one' : `Paste your ${row.label} key${row.asks_address ? ', if it needs one' : ''}`) : null;
    let model = null;
    if (models) {
      model = field('text', 'Model', 'Type or pick a model');
      const names = el('datalist');
      names.id = 'model-names';
      names.append(...models.map((name) => { const option = el('option'); option.value = name; return option; }));
      model.setAttribute('list', names.id);
      form.append(names);
    }
    const save = el('button', 'main', models ? 'Use this model' : row.id === thinking.chosen ? 'Check and save' : 'Use this');
    save.type = 'submit';
    const line = el('div', 'thinker-acts');
    line.append(save);
    if (row.keys_page && row.needs_key && !models) {
      const get = el('a', '', 'Get a key');
      get.href = cloud ? 'https://chaseos.ai/account' : row.keys_page;
      get.target = '_blank';
      get.rel = 'noopener';
      line.append(get);
    }
    if (row.id === thinking.chosen && !cloud && !models && row.group !== 'Advanced') line.append(button('link', 'Change model', () => send1('?')));
    if (cloud ? setup.key.saved : row.saved) {
      line.append(button('link danger', removeArmed ? 'Press again to remove the key' : 'Remove the key', async () => {
        if (!removeArmed) { removeArmed = true; draw(); return; }
        removeArmed = false;
        try {
          if (cloud) setup.key = (await api('/v1/agent/setup/key/remove', {})).key;
          else await api('/v1/agent/setup/thinking/forget', { provider: row.id });
          await fresh();
        } catch (error) { report(error); }
      }));
    }
    const result = el('p', 'result');
    result.setAttribute('role', 'status');
    form.append(line, result);
    const fresh = async () => { thinking = await api('/v1/agent/setup/thinking'); if (settingsTab === 'key') draw(); refreshStatus().catch(() => {}); };
    async function send1(wantsModels) {
      const typed = key ? key.value.trim() : '';
      if (key) key.value = '';
      save.disabled = true;
      result.className = 'result';
      result.textContent = row.needs_key ? `Checking with ${row.label}…` : 'Checking…';
      try {
        let credits = '';
        if (cloud && typed) {
          const reply = await api('/v1/agent/setup/key', { key: typed });
          setup.key = reply.key;
          if (reply.check && typeof reply.check.credits === 'number') credits = ` ${Math.round(reply.check.credits).toLocaleString()} credits left.`;
          else if (reply.check && reply.check.ok === false) credits = ` ${reply.check.reason}`;
        }
        const reply = await api('/v1/agent/setup/thinking', { provider: row.id, ...(typed && !cloud ? { key: typed } : {}), ...(address && address.value.trim() ? { base_url: address.value.trim() } : {}), ...(model ? { model: model.value.trim() } : {}) });
        if (!reply.chosen || wantsModels) { models = reply.models; await fresh(); const box = $('settings-body').querySelector('.thinker-form input'); if (box) box.focus(); return; }
        choosing = '';
        models = null;
        await fresh();
        const said = $('settings-body').querySelector('.dot span');
        if (said) said.textContent += `.${credits} ${reply.live ? 'Ready.' : 'Restart Chaser to use it.'}`;
      } catch (error) {
        save.disabled = false;
        result.className = 'result fail';
        result.textContent = error.message;
      }
    }
    form.addEventListener('submit', (event) => { event.preventDefault(); if (model && !model.value.trim()) { model.focus(); return; } send1(''); });
    return form;
  }

  // Who you are, in your own words. Each answer saves when you leave it, and all of them are optional.
  function youTab(body) {
    const result = el('p', 'result');
    result.setAttribute('role', 'status');
    const saved = (words) => { result.className = 'result ok'; result.textContent = words; };
    const failed = (error) => { result.className = 'result fail'; result.textContent = error.message; };
    const profile = (change) => api('/v1/agent/memory/profile', change).then((value) => { about = value; hello(); saved('Saved.'); }).catch(failed);
    const ask1 = (title, note, value, limit, hint, keep, tall) => {
      const label = el('label', 'ask-you');
      const input = el(tall ? 'textarea' : 'input');
      if (!tall) input.type = 'text';
      input.value = value;
      input.maxLength = limit;
      input.placeholder = hint;
      input.addEventListener('change', () => keep(input.value.trim()));
      label.append(el('b', '', title), ...(note ? [el('small', '', note)] : []), input);
      return label;
    };
    const mine = about || { call: '', work: '', style: '', more: '', on: true };
    const sign = (reviewer) => api('/v1/agent/setup/profile', { reviewer }).then((value) => { setup = value; hello(); saved(reviewer ? `Approvals will be signed "${reviewer}".` : 'Approvals won\'t carry a name.'); }).catch(failed);
    // A name this computer already has, offered beside the box. It's used only if you press it.
    const here = setup.name_here || '';
    const offer = (label, name, keep) => {
      const input = label.querySelector('input');
      if (name && !input.value) {
        const use = button('link use-name', `Use ${name}`, (event) => { event.preventDefault(); input.value = name; use.remove(); keep(name); });
        label.append(use);
      }
      return label;
    };
    body.append(
      el('p', 'big', 'Tell Chaser about you'),
      el('p', 'hint', 'All of it is optional. It stays on this computer and helps Chaser answer in a way that suits you.'),
    );
    panel.quicker(body);
    body.append(
      offer(ask1('What should Chaser call you?', '', mine.call, 60, 'A name or nickname', (call) => profile({ call })), (here || setup.reviewer || '').split(' ')[0], (call) => profile({ call })),
      offer(ask1('Your full name', 'Every yes or no you give is signed with it, so each receipt shows who decided.', setup.reviewer || '', 60, 'First and last name', sign), here.includes(' ') ? here : '', sign),
      ask1('What do you do?', '', mine.work, 200, 'Your work, studies or what you\'re building', (work) => profile({ work })),
      ask1('How do you like your answers?', '', mine.style, 1000, 'Short, with the reason after. No jargon.', (style) => profile({ style }), true),
      ask1('Anything else Chaser should know?', 'Leave out anything you wouldn\'t want used. You decide what it may remember in Memory.', mine.more, 1000, 'What you care about, who you work with, what you\'re learning', (more) => profile({ more }), true),
    );
    const use = item('Use this in tasks', 'Each task that uses it says so. A private task never does.', toggle(mine.on, 'Use this in tasks', (on) => profile({ on }).then(renderSettings)));
    use.style.marginTop = '26px';
    body.append(use, result);
  }

  function memoryTab(body) { panel.memorySettings(body, async () => { if (settingsTab !== 'memory') return; body.replaceChildren(); await panel.memorySettings(body, async () => renderSettings()); }).catch(report); }

  function lookTab(body) {
    const now = look.get();
    const pickTheme = (id) => { look.set({ theme: id }); renderSettings(); };
    const dark = document.documentElement.dataset.ground === 'dark';
    const worn = document.documentElement.dataset.theme;
    // Changing between light and dark keeps the colour family you're wearing.
    const PAIRS = [['grove', 'grove-night'], ['clay', 'ember'], ['iris', 'orchid'], ['grove', 'lime']];
    const mode = (value) => {
      if (value === 'auto') { pickTheme('auto'); return; }
      const to = value === 'dark' ? 1 : 0;
      if (now.theme !== 'auto' && dark === Boolean(to)) return;
      pickTheme(dark === Boolean(to) ? worn : (PAIRS.find((pair) => pair[1 - to] === worn) || PAIRS[0])[to]);
    };
    const themes = (wantDark) => {
      const box = el('div', 'themes');
      box.setAttribute('role', 'radiogroup');
      box.setAttribute('aria-label', wantDark ? 'Dark themes' : 'Light themes');
      for (const [id, name, , canvas, frame, first, second] of look.THEMES.filter((theme) => theme[2] === wantDark)) {
        const node = button('theme', '', () => pickTheme(id));
        node.setAttribute('role', 'radio');
        node.setAttribute('aria-checked', String(worn === id));
        const picture = el('span');
        for (const [key, value] of Object.entries({ canvas, frame, first, second })) picture.style.setProperty(`--${key}`, value);
        picture.append(...Array.from({ length: 5 }, () => el('i')));
        node.append(picture, el('b', '', name));
        box.append(node);
      }
      return box;
    };
    const wide = (row) => { row.classList.add('wide'); return row; };
    body.append(el('p', 'big', 'How should Chaser look?'),
      item('Light or dark', 'Match Windows changes with your computer.', oneOf([['light', 'Light'], ['dark', 'Dark'], ['auto', 'Match Windows']], now.theme === 'auto' ? 'auto' : dark ? 'dark' : 'light', 'Light or dark', mode)),
      el('h3', 'rail-title', 'Light'), themes(false), el('h3', 'rail-title', 'Dark'), themes(true),
      item('Text size', '', oneOf([['small', 'Small'], ['normal', 'Normal'], ['large', 'Large']], now.size, 'Text size', (size) => { look.set({ size }); renderSettings(); })),
      item('Chaser moves', 'It shows what it\'s doing: thinking, looking, asking, finished. Off keeps it still.', toggle(now.motion !== 'off', 'Chaser moves', (on) => { look.set({ motion: on ? 'on' : 'off' }); renderSettings(); })),
      ...(overlay.hosted ? [wide(item('When it\'s small', 'Just Chaser\'s face, a head in a box with the microphone under it, a tab on the side of the screen, or nothing at all until something needs you. Its icon always stays by the clock.', oneOf([['mini', 'Just the face'], ['icon', 'In a box'], ['side', 'At the side'], ['rest', 'Nothing at all']], overlay.shape(), 'When it\'s small', (value) => { overlay.useShape(value); renderSettings(); })))] : []),
      ...(overlay.hosted && overlay.choices() ? popUps(overlay.choices(), item) : []),
      item('Side panels', 'Drag their edges to size them. Ctrl+B hides the menu and Ctrl+J the task panel.', button('control', 'Usual sizes', look.sides.reset)));
  }

  // What Chaser may come up for while it's small or put away. An approval still shows by the clock, so turning it off never loses one.
  function popUps(now, item) {
    const row = (what, title, note) => item(title, note, toggle(Boolean(now[what]), title, (on) => { overlay.choose(what, on); renderSettings(); }));
    return [el('h3', 'rail-title', 'Pop-ups'),
      row('needs', 'When something needs you', now.needs ? 'Chaser comes up for a moment, then goes back.' : 'Nothing comes up. The count on Chaser\'s icon by the clock still shows what\'s waiting.'),
      row('ends', 'When work finishes or fails', ''),
      row('reminders', 'Reminders', 'The things you asked Chaser to remind you about.'),
      el('p', 'hint small', 'They always wait while you\'re full screen, presenting, sharing your screen or in do not disturb.'),
      el('h3', 'rail-title', 'Screenshots'),
      row('capture', 'Show Chaser in screenshots', now.capture ? 'Screen shares and recordings show it too, with whatever it says.' : 'It\'s left out of screenshots, screen shares and recordings.')];
  }

  function chordFrom(event) {
    let key = '';
    if (/^Key[A-Z]$/.test(event.code)) key = event.code.slice(3);
    else if (/^Digit[0-9]$/.test(event.code)) key = event.code.slice(5);
    else if (/^F([1-9]|1[01])$/.test(event.key)) key = event.key;
    else if (event.code === 'Space') key = 'Space';
    else if (NAMED_KEYS[event.key] || event.code === 'Pause') key = NAMED_KEYS[event.key] || 'Pause';
    if (!key) return null;
    return [event.ctrlKey && 'Ctrl', event.altKey && 'Alt', event.shiftKey && 'Shift', event.metaKey && 'Win', key].filter(Boolean).join('+');
  }

  // --- The keys, drawn as keys. They light while you hold the real ones. ---

  const KEY_NAMES = { Control: 'ctrl', Alt: 'alt', Shift: 'shift', Meta: 'win' };
  let down = [];  // the keys held now
  let most = [];  // the most held at once, while choosing new ones
  function keycap(name) {
    const node = el('kbd', 'key');
    node.dataset.key = name.toLowerCase();
    if (name === 'Win') {
      const mark = el('i', 'win-mark');
      for (let pane = 0; pane < 4; pane += 1) mark.append(el('i'));
      node.append(mark, el('span', 'unseen', 'Windows key'));
    } else node.append(el('span', '', name));
    return node;
  }
  function keycaps(names) {
    const group = el('span', 'keycaps');
    names.forEach((name, place) => { if (place) group.append(el('span', 'plus', '+')); group.append(keycap(name)); });
    return group;
  }
  // A set of keys lights only for its own keys, so holding Ctrl and Windows doesn't light every Ctrl on the page.
  function light() {
    for (const group of document.querySelectorAll('.keycaps')) {
      const keys = [...group.querySelectorAll('.key')];
      const own = new Set(keys.map((key) => key.dataset.key));
      const mine = down.length > 0 && down.every((name) => own.has(name));
      for (const key of keys) key.classList.toggle('lit', mine && down.includes(key.dataset.key));
      group.classList.toggle('all', mine && down.length === own.size);
    }
  }
  function pressed(names) {
    down = names;
    if (capturing) {
      if (names.length > most.length) { most = names; const shown = document.querySelector('.choosing'); if (shown) shown.replaceChildren(keycaps(names.map((name) => ({ ctrl: 'Ctrl', alt: 'Alt', shift: 'Shift', win: 'Win' })[name] || name))); }
      const chosen = most;
      if (!names.length && chosen.length > 1 && capturing === 'talk') saveShortcut('talk', chosen.join('+'));  // let go with no letter: these are keys to hold
      if (!names.length) most = [];
    }
    light();
  }
  // Chaser's window says which keys are down. In an ordinary browser the page only knows while it's in front.
  function byPage(event) {
    if (overlay.hosted || $('settings').hidden || settingsTab !== 'shortcuts') return;
    const name = KEY_NAMES[event.key] || (event.code === 'Space' ? 'space' : (NAMED_KEYS[event.key] || event.key).toLowerCase());
    if (event.repeat) return;
    pressed(event.type === 'keydown' ? [...new Set([...down, name])] : down.filter((other) => other !== name));
  }
  window.addEventListener('keydown', byPage, true);
  window.addEventListener('keyup', byPage, true);
  window.addEventListener('blur', () => { if (!overlay.hosted && down.length) pressed([]); });

  // Hold the keys and see what happens, before it matters. The picture is the one Chaser wears when it's small.
  const PRACTICE = {
    off: ['dormant', 'Hold the keys, say something, then let go. This is practice, so nothing is sent.'],
    opening: ['tracking', 'One moment…'],
    listening: ['tracking', 'Listening. Let go when you\'re done.'],
    reading: ['compiling', 'Working out what you said, on this computer.'],
    fail: ['uncertain', ''],
    heard: ['approved', 'That\'s what Chaser heard. Outside practice, it would start on it.'],
  };
  function practiceBox() {
    const box = el('div', 'practice');
    const board = el('div', 'board');
    const picture = el('span', 'face demo');
    const image = el('img');
    image.alt = '';
    const ring = el('span', 'signal');
    ring.append(el('b'));
    for (let i = 0; i < 5; i += 1) ring.append(el('i'));
    const pictureStage = el('span', 'stage');
    pictureStage.append(image);
    picture.append(pictureStage, ring);
    picture.setAttribute('aria-hidden', 'true');
    const talk = setup.shortcuts.find((item) => item.name === 'talk');
    const choosingNow = capturing === 'talk';
    const caps = choosingNow ? el('div', 'choosing') : keycaps(talk && talk.keys.length ? talk.keys : talkKeys().split('+'));
    if (choosingNow) caps.append(el('span', '', 'Hold the keys you want'));
    const words = el('p', 'live-words');
    const heard = el('p', 'heard');
    words.setAttribute('aria-hidden', 'true');
    const over = el('div', 'over');
    over.append(caps, words, heard);
    board.append(picture, over);
    const said = el('p', 'practice-line');
    said.setAttribute('role', 'status');
    const mic = button('control', 'Or hold this', undefined, '', 'mic');
    mic.addEventListener('pointerdown', voice.mic);
    const line = el('div', 'practice-foot');
    line.append(said, mic);
    const twice = el('p', 'hint small', 'Tap them twice and you can let go: Chaser keeps listening until you press them once more. Esc cancels.');
    box.append(board, line, twice);
    let kept = false;  // what was heard stays up when the microphone shuts
    const tell = (name, text) => {
      if (name === 'off' && kept) return;
      kept = name === 'heard' || name === 'fail';
      const [face, note] = PRACTICE[name] || PRACTICE.off;
      image.src = `/assets/motion/${face}.png`;
      heard.textContent = name === 'heard' ? text : '';
      board.dataset.now = name;
      said.textContent = choosingNow ? 'Hold them together, then let go to keep them. Esc keeps the ones you have.' : name === 'fail' ? text : name === 'listening' && voice.locked() ? 'Hands free. Press the keys once when you\'re done.' : note;
    };
    tell('off');
    voice.practise(tell);
    return box;
  }

  // Ctrl and the Windows key are only where it starts.
  function talkChoice() {
    const now = talkKeys();
    const ready = [['Ctrl+Win', 'Ctrl + Windows'], ['Alt+Win', 'Alt + Windows'], ['Ctrl+Alt+Shift+Space', 'Ctrl + Alt + Shift + Space']];
    const own = !ready.some(([chord]) => chord === now);
    const box = el('div', 'talk-choice');
    const choosingNow = capturing === 'talk';
    box.append(el('p', 'big', 'Which keys do you want to hold?'),
      oneOf([...ready, ['own', own && !choosingNow ? 'My own keys' : 'Choose my own']], own || choosingNow ? 'own' : now, 'The keys you hold to talk', (value) => {
        if (value === 'own') { most = []; capturing = 'talk'; renderSettings(); $('settings-body').scrollTop = 0; } else saveShortcut('talk', value);
      }));
    return box;
  }

  function shortcutsTab(body) {
    body.append(el('p', 'big', 'Hold the keys and talk'), practiceBox(), talkChoice(), el('p', 'big', 'Chaser\'s other keys'), el('p', 'hint', 'They work in every app. Press the keys shown to change them, then press the new ones.'));
    const list = el('div', 'keys');
    const order = ['summon', 'talk', 'stop', 'stop_fallback', 'take_over'];
    for (const item of setup.shortcuts.filter((row) => row.name !== 'talk').sort((a, b) => order.indexOf(a.name) - order.indexOf(b.name))) {
      const line = el('div', 'key-row');
      const caps = button(`caps${capturing === item.name ? ' listening' : ''}`, undefined, () => { capturing = capturing === item.name ? null : item.name; renderSettings(); });
      caps.setAttribute('aria-label', `Change ${item.title}`);
      if (capturing === item.name) caps.append(el('span', '', 'Press the new keys… (Esc to cancel)'));
      else caps.append(keycaps(item.keys.length ? item.keys : [item.chord]));
      const [state, words] = SHORTCUT_STATE[item.state] || SHORTCUT_STATE.unknown;
      line.append(el('span', 'key-title', item.title), caps, dot(state, item.problem || words));
      list.append(line);
    }
    body.append(list, el('p', 'result', ''), el('p', 'hint small', 'If you use a page Chaser is working on, it pauses there until you say it may carry on.'), el('p', 'hint small', setup.shortcuts_note),
      button('link', 'Back to the standard keys', async () => {
        try { setup = await api('/v1/agent/setup/shortcuts', { reset: true }); overlay.keysChanged(); voice.keys(talkKeys()); renderSettings(); } catch (error) { report(error); }
      }));
  }

  async function saveShortcut(name, chord) {
    capturing = null;
    most = [];
    try {
      setup = await api('/v1/agent/setup/shortcuts', { name, chord });
      overlay.keysChanged();
      voice.keys(talkKeys());
      renderSettings();
    } catch (error) {
      renderSettings();
      const shown = $('settings-body').querySelector('.result');
      shown.className = 'result fail';
      shown.textContent = error.message;
    }
  }

  function checksTab(body) {
    body.append(el('p', 'big', 'Is Chaser ready?'), el('p', 'hint', 'What Chaser needs on this computer. The key check asks ChaseOS Cloud for your balance, which costs nothing.'));
    const list = el('div', 'checks');
    list.append(el('p', 'hint', 'Checking…'));
    body.append(list, button('link', 'Check again', () => renderSettings()));
    point.connections(body);
    api('/v1/agent/setup/checks?online=1').then((found) => {
      if (settingsTab !== 'checks') return;
      list.replaceChildren(...found.rows.map((item) => {
        const line = el('div', `check ${item.state}`);
        line.append(el('i', '', MARK[item.state]), el('b', '', item.title), el('span', '', item.detail));
        if (item.fix && (item.state === 'warn' || item.state === 'fail')) line.append(el('small', '', item.fix));
        return line;
      }));
    }).catch((error) => { list.replaceChildren(el('p', 'result fail', error.message)); });
  }

  // Version, licence, notices and the legal pages. The words are in the page itself, and need no token.
  function aboutTab(body) {
    body.append($('about').content.cloneNode(true));
    body.querySelector('.about-version').textContent = version;
    const box = el('section', 'newer');
    body.querySelector('.about-version').closest('h3').after(box);
    const draw = (found) => {
      const words = found.newer ? `Chaser ${found.latest} is out. Run the new installer over this one, and your settings stay.` : found.fault ? `${found.fault}. Try again in a while.` : found.latest ? 'You have the newest version.' : 'Not checked yet.';
      const line = el('p', '', words);
      const acts = el('div', 'acts');
      if (found.newer) {
        const go = el('a', 'control', `Get ${found.latest}`);
        go.href = found.link;
        go.target = '_blank';
        go.rel = 'noopener';
        acts.append(go);
      }
      acts.append(button('link', 'Check now', () => { line.textContent = 'Checking…'; api('/v1/agent/updates', { now: true }).then(draw).catch(report); }),
        button('link', found.on ? 'Stop checking each day' : 'Check once a day', () => api('/v1/agent/updates', { on: !found.on }).then(draw).catch(report)));
      box.replaceChildren(line, acts, el('small', 'quiet', 'Chaser asks the public release page. It sends nothing about you or your computer, and never installs anything itself.'));
    };
    api('/v1/agent/updates').then(draw).catch(() => {});
    body.append(aboutChaseOS());
  }

  // Where Chaser fits in ChaseOS. Someone who already has it isn't told about it again.
  function aboutChaseOS() {
    const box = el('section', 'chaseos');
    if (setup && setup.chaseos_here) box.append(el('h3', '', 'ChaseOS is on this computer'), el('p', '', 'Good to have both. Chaser keeps its own work, keys and memories, and runs with or without it.'));
    else box.append($('chaseos').content.cloneNode(true));
    return box;
  }

  // --- Drawers and the file viewer. ---

  function toggleDrawer(build) {
    const box = $('drawer');
    if (!box.hidden && box.dataset.kind === build.name) { box.hidden = true; return; }
    box.dataset.kind = build.name;
    build(box).then(() => { box.hidden = false; }).catch(report);
  }

  function pick(title, small, act, on) {
    const node = button(`pick${on ? ' on' : ''}`, '', act);
    node.append(el('b', '', title), el('small', '', small));
    return node;
  }

  async function recentDrawer(box) {
    const { sessions } = await api('/v1/agent/sessions');
    box.replaceChildren(...(sessions.length ? sessions.slice(0, 12).map((item) => pick(item.title, STATUS_TEXT[item.status] || item.status, () => select(item.id), item.id === current)) : [el('p', 'pick', 'Nothing yet.')]));
  }

  async function filesDrawer(box) {
    const artifacts = await refreshFiles();
    const rank = (item) => (/brief\.html$/.test(item.name) ? 0 : /\.html$/.test(item.name) ? 1 : /email\.txt$/.test(item.name) ? 2 : 3);
    box.replaceChildren(...[...artifacts].sort((a, b) => rank(a) - rank(b)).slice(0, 40)
      .map((item) => pick(item.name, `${Math.max(1, Math.round(item.bytes / 1024))} KB`, () => { box.hidden = true; openFile(item.name); })));
  }

  async function openFile(name, session) {
    const response = await fetch(`/v1/agent/sessions/${session || current}/artifacts/${name.split('/').map(encodeURIComponent).join('/')}`, { headers: { Authorization: `Bearer ${token}` } });
    if (!response.ok) { $('notice').textContent = 'That file could not be opened.'; return; }
    $('viewer-title').textContent = name;
    const frame = $('viewer-frame');
    const text = $('viewer-text');
    if (name.endsWith('.html')) {
      frame.src = URL.createObjectURL(await response.blob());
      frame.hidden = false;
      text.hidden = true;
    } else {
      text.textContent = await response.text();
      text.hidden = false;
      frame.hidden = true;
    }
    fit(VIEWING);
    $('viewer').showModal();
  }

  let missed = 0;
  async function tick() {
    if (polling) return;
    polling = true;
    try {
      await refreshSession();
      missed = 0;
      if ($('notice').textContent.startsWith('Lost')) $('notice').textContent = '';
    } catch (error) {
      if ((missed += 1) < 2) return;  // one slow moment isn't lost contact
      setTop({ tone: 'blocked', state: 'Not connected', meta: '', doing: 'lost' });
      setNow('Chaser isn\'t answering. It may be restarting.');
      $('notice').textContent = `Lost contact with Chaser: ${error.message}`;
    } finally { polling = false; }
  }

  const flip = () => { if (!voice.touch()) setOpen(!open); };
  $('toggle').addEventListener('click', flip);
  $('toggle-text').addEventListener('click', flip);
  $('chevron').addEventListener('click', flip);
  $('send').addEventListener('click', send);
  $('stop').addEventListener('click', () => { voice.quiet(); if (current) api(`/v1/agent/sessions/${current}/cancel`, {}).then(refreshSession).catch(report); });
  $('new-work').addEventListener('click', () => { select(null); $('input').focus(); });
  $('recent-button').addEventListener('click', () => toggleDrawer(recentDrawer));
  $('files-button').addEventListener('click', () => toggleDrawer(filesDrawer));
  $('settings-button').addEventListener('click', () => ($('settings').hidden ? openSettings('you', false) : closeSettings()));
  $('new-task').addEventListener('click', () => { select(null); $('input').focus(); });
  $('private').addEventListener('click', () => { setPrivate(!isPrivate()); $('input').focus(); });
  $('settings-close').addEventListener('click', closeSettings);
  $('welcome-start').addEventListener('click', () => openSettings('you', true));
  $('route').addEventListener('click', () => openSettings('key', false));
  $('viewer-close').addEventListener('click', () => $('viewer').close());
  $('viewer').addEventListener('close', () => fit(open ? EXPANDED : COLLAPSED));
  $('input').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); send(); }
  });
  $('input').addEventListener('input', (event) => grow(event.target));
  document.addEventListener('keydown', (event) => {
    if (capturing) {
      if (['Control', 'Alt', 'Shift', 'Meta', 'AltGraph'].includes(event.key)) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.key === 'Escape') { capturing = null; renderSettings(); return; }
      const chord = chordFrom(event);
      if (chord) saveShortcut(capturing, chord);
      return;
    }
    if (event.key !== 'Escape' || $('viewer').open) return;
    if (!$('settings').hidden) closeSettings();
    else if (panel.shown()) panel.open('');
    else if (!$('drawer').hidden) $('drawer').hidden = true;
    else if (open) setOpen(false);
  }, true);

  async function start() {
    token = readToken();
    if (!token) {
      setMotion('blocked');
      setTop({ tone: 'blocked', state: 'Not connected', doing: 'lost' });
      setNow('Open this with: chaser open');
      return;
    }
    setOpen(false);
    panel.begin({ api, select, fill, openFile, home: closeSettings, opening: () => { setOpen(true); closeSettings(); }, page, settings: (tab) => openSettings(tab, false) });
    panel.caughtUp();
    voice.begin({
      api, tell, fill, keycaps, keys: talkKeys,
      sound: (path, body) => ask(path, body).then((response) => response.blob()),
      top: (line) => { over = line; drawTop(); setMotion(lastMotion || 'dormant'); },
      talking: overlay.talking,
      ears: overlay.ears,
      peek: overlay.peek,
      small: overlay.small,
      pointed: point.pointed,
      asking: () => (shownSession && shownSession.pending ? shownSession.pending.kind || 'approval' : ''),
    });
    point.begin({ api });
    overlay.begin({
      api, select, setOpen, openFile, statusText: STATUS_TEXT,
      current: () => current,
      resting: drawResting,
      pressed,
      refresh: () => refreshSession().catch(report),
      reloadSettings: () => { if (!$('settings').hidden) loadSetup().then(renderSettings).catch(report); },
    });
    // A resize asked for while the page is still loading is ignored, so ask again once it has.
    const refit = () => setTimeout(() => { if (!overlay.hosted && !$('viewer').open) { sized = ''; fit(open ? EXPANDED : COLLAPSED); } }, 200);
    window.addEventListener('load', refit);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) refit(); });
    select(null);
    loadSetup().catch(() => {});
    fetch('/console/about.json').then((response) => response.json()).then((about) => { version = about.version || ''; }).catch(() => {});
    // Pick up where things stand: something running or waiting comes back into view.
    try {
      const status = await refreshStatus();
      const resume = (status.waiting_for_operator || [])[0] || (status.active_sessions || [])[0];
      if (resume) select(resume);
    } catch (error) { report(error); }
    setInterval(tick, 1500);
    setInterval(() => refreshStatus().catch(() => {}), 8000);
  }

  start();
})();
