// Runs beside each page Chaser works in, in a world of its own: it shares the page's elements but none of
// its code, so the page can't call it, read it or change what it reports. It reads the page as text with a
// number on everything that can be pressed or filled in, finds one of those again safely, shows that Chaser
// is there, and notices when the person starts using the page themselves.
(() => {
  'use strict';
  if (globalThis.chaser || window !== window.top) return;

  const MAX_TEXT = 40000;
  const MAX_ELEMENTS = 260;
  const MAX_NODES = 15000;
  const PRESSABLE = 'a[href],area[href],button,input,select,textarea,summary,[role="button"],[role="link"],[role="checkbox"],[role="radio"],[role="switch"],[role="tab"],[role="menuitem"],[role="menuitemcheckbox"],[role="menuitemradio"],[role="option"],[role="combobox"],[role="textbox"],[role="searchbox"],[contenteditable=""],[contenteditable="true"],[contenteditable="plaintext-only"],[onclick]';
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'CANVAS', 'VIDEO', 'AUDIO', 'OBJECT', 'EMBED', 'HEAD']);
  const BLOCK = /^(ADDRESS|ARTICLE|ASIDE|BLOCKQUOTE|DD|DETAILS|DIALOG|DIV|DL|DT|FIELDSET|FIGCAPTION|FIGURE|FOOTER|FORM|H[1-6]|HEADER|HR|LI|MAIN|NAV|OL|P|PRE|SECTION|TABLE|TR|UL)$/;

  let snapshot = 0;
  let refs = new Map();
  let acting = false;
  let marker = null;

  const tell = (what) => { try { globalThis.chaserTell(JSON.stringify(what)); } catch (_) { /* Nobody is listening. */ } };
  const tidy = (text, limit = 140) => { const flat = String(text || '').replace(/\s+/g, ' ').trim(); return flat.length > limit ? `${flat.slice(0, limit - 1)}…` : flat; };
  const shown = (el, opacity) => (el.checkVisibility ? el.checkVisibility({ visibilityProperty: true, opacityProperty: opacity }) : el.getClientRects().length > 0);

  // A label wrapped round a list holds the list's options too, and they aren't part of its name.
  function labelText(label) {
    if (!label.querySelector('select,textarea')) return label.innerText;
    const words = [];
    const texts = document.createTreeWalker(label, NodeFilter.SHOW_TEXT);
    while (texts.nextNode()) {
      const box = texts.currentNode.parentElement;
      if (!box.closest('select,textarea,script,style') && shown(box, true)) words.push(texts.currentNode.data);
    }
    return words.join(' ');
  }

  // What a person sees comes first. A hidden label that says something else is added, never swapped in.
  function nameOf(el) {
    const type = (el.type || '').toLowerCase();
    let seen = '';
    if (el instanceof HTMLInputElement && ['submit', 'button', 'reset'].includes(type)) seen = el.value || (type === 'submit' ? 'Submit' : type === 'reset' ? 'Reset' : '');
    else if (el.labels && el.labels.length) seen = [...el.labels].map(labelText).join(' ');
    else if (!('value' in el) || el instanceof HTMLButtonElement) seen = el.innerText || [...el.querySelectorAll('img[alt]')].map((img) => img.alt).join(' ');
    const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean).map((id) => (el.getRootNode().getElementById ? el.getRootNode().getElementById(id) : null)).filter(Boolean).map((node) => node.innerText).join(' ');
    const said = by || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('alt') || '';
    seen = tidy(seen);
    const extra = tidy(said);
    if (!seen) return extra || tidy(el.getAttribute('name') || '');
    return extra && !seen.toLowerCase().includes(extra.toLowerCase()) && !extra.toLowerCase().includes(seen.toLowerCase()) ? tidy(`${seen} (${extra})`) : seen;
  }

  function describe(el) {
    const tag = el.tagName;
    const role = (el.getAttribute('role') || '').toLowerCase();
    const type = tag === 'INPUT' ? (el.type || 'text').toLowerCase() : '';
    const form = el.form || el.closest('form');
    let kind = 'button';
    if (tag === 'SELECT') kind = 'choice';
    else if (type === 'checkbox' || type === 'radio' || ['checkbox', 'radio', 'switch', 'menuitemcheckbox', 'menuitemradio'].includes(role)) kind = 'tick';
    else if (type === 'password') kind = 'password';
    else if (type === 'file') kind = 'file';
    else if (tag === 'TEXTAREA' || el.isContentEditable || ['textbox', 'searchbox'].includes(role) || (tag === 'INPUT' && !['submit', 'button', 'reset', 'image', 'range', 'color'].includes(type))) kind = 'field';
    else if ((tag === 'A' || tag === 'AREA') && /^https?:$/.test(el.protocol)) kind = 'link';
    const search = type === 'search' || role === 'searchbox' || Boolean(el.closest('[role="search"], search'))
      || Boolean(form && (form.method || 'get') === 'get' && form.querySelector('input[type="search"], input[name="q"], input[name="query"], input[name="search"]'));
    const row = { kind, name: nameOf(el) };
    if (kind === 'link') row.href = el.href;
    if (search) row.search = true;
    if (el.hasAttribute('download')) row.download = true;
    if (['submit', 'image'].includes(type) || (tag === 'BUTTON' && form && el.type === 'submit')) row.submit = true;
    if (el.autocomplete) row.autocomplete = el.autocomplete;
    if (kind === 'field' && !(form && form.querySelector('input[type="password"]'))) row.value = tidy(el.isContentEditable ? el.innerText : el.value, 80);
    if (kind === 'tick') row.on = el.checked === true || el.getAttribute('aria-checked') === 'true';
    if (kind === 'choice') { row.value = tidy(el.selectedOptions[0] && el.selectedOptions[0].label, 80); row.options = [...el.options].slice(0, 40).map((option) => tidy(option.label, 60)); }
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') row.off = true;
    return row;
  }

  function line(ref, row) {
    const more = [];
    if (row.kind === 'tick') more.push(row.on ? 'on' : 'off');
    if (row.value) more.push(`now "${row.value}"`);
    if (row.options) more.push(`one of: ${row.options.join(' | ')}`);
    if (row.off) more.push('unavailable');
    return `[${ref} ${row.kind} "${row.name}"${more.length ? `, ${more.join(', ')}` : ''}]`;
  }

  function read() {
    snapshot += 1;
    refs = new Map();
    const elements = {};
    const parts = [];
    let size = 0;
    let nodes = 0;
    let cut = false;
    const put = (text) => { if (size > MAX_TEXT) { cut = true; return; } parts.push(text); size += text.length; };

    const walk = (node, pointer) => {
      if (cut || (nodes += 1) > MAX_NODES) { cut = true; return; }
      if (node.nodeType === Node.TEXT_NODE) { const text = node.data.replace(/\s+/g, ' '); if (text.trim()) put(text); return; }
      if (node.nodeType !== Node.ELEMENT_NODE && node.nodeType !== Node.DOCUMENT_FRAGMENT_NODE) return;
      if (node.nodeType === Node.ELEMENT_NODE) {
        if (node === marker || SKIP.has(node.tagName.toUpperCase())) return;
        const active = node.matches(PRESSABLE) && node.type !== 'hidden';
        if (!shown(node, !active)) return;
        if (node.tagName === 'IFRAME') {
          let from = 'this site';
          try { from = new URL(node.src).host || from; } catch (_) { /* An empty frame. */ }
          put(`\n[a frame from ${from}, not read]\n`);
          return;
        }
        // Plenty of pages make a plain box act as a button. The hand cursor is how a person can tell.
        const hand = !active && !pointer && getComputedStyle(node).cursor === 'pointer' && node.getClientRects().length > 0 && !node.querySelector(PRESSABLE);
        if (active || hand) {
          if (refs.size >= MAX_ELEMENTS) { cut = true; return; }
          const ref = `${snapshot}.${refs.size + 1}`;
          const row = describe(node);
          refs.set(ref, { el: node, name: row.name });
          elements[ref] = row;
          put(` ${line(ref, row)} `);
          if (BLOCK.test(node.tagName)) put('\n');
          return;
        }
      }
      const block = node.nodeType === Node.ELEMENT_NODE && (BLOCK.test(node.tagName) || node.tagName === 'BR');
      if (block) put(/^H[1-6]$/.test(node.tagName) ? '\n\n# ' : '\n');
      const inside = pointer || (node.nodeType === Node.ELEMENT_NODE && getComputedStyle(node).cursor === 'pointer');
      const children = node.shadowRoot ? node.shadowRoot.childNodes : node.tagName === 'SLOT' && node.assignedNodes().length ? node.assignedNodes() : node.childNodes;
      for (const child of children) walk(child, inside);
      if (block) put('\n');
    };
    if (document.body) walk(document.body, false);
    return {
      url: location.href, title: tidy(document.title, 200), elements, cut,
      text: parts.join('').replace(/[ \t]+/g, ' ').replace(/ ?\n ?/g, '\n').replace(/\n{3,}/g, '\n\n').trim(),
    };
  }

  const reaches = (from, el) => { for (let node = from; node; node = node.parentNode || node.host) if (node === el) return true; return false; };

  // Finds a numbered thing again. If the page swapped it for something else since it was read, this says so.
  function locate(ref) {
    const kept = refs.get(ref);
    if (!kept || !kept.el.isConnected) return { problem: 'gone' };
    const { el } = kept;
    const name = nameOf(el);
    if (name !== kept.name) return { problem: 'changed', name };
    if (el.disabled) return { problem: 'unavailable' };
    el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
    const rect = [...el.getClientRects()].find((box) => box.width > 0 && box.height > 0) || (el.labels && el.labels[0] && el.labels[0].getBoundingClientRect());
    if (!rect || !rect.width) return { problem: 'hidden' };
    const x = Math.min(Math.max(rect.left + rect.width / 2, 1), innerWidth - 1);
    const y = Math.min(Math.max(rect.top + rect.height / 2, 1), innerHeight - 1);
    if (marker) marker.style.display = 'none';
    let hit = document.elementFromPoint(x, y);
    while (hit && hit.shadowRoot && hit.shadowRoot.elementFromPoint(x, y) && hit.shadowRoot.elementFromPoint(x, y) !== hit) hit = hit.shadowRoot.elementFromPoint(x, y);
    if (marker) marker.style.display = '';
    const label = hit && hit.closest && hit.closest('label');
    if (!hit || !(reaches(hit, el) || (label && label.control === el))) return { problem: 'covered', by: hit ? tidy(hit.innerText || hit.tagName, 60) : '' };
    return { x, y, url: location.href };
  }

  function selectAll(ref) {
    const kept = refs.get(ref);
    if (!kept || !kept.el.isConnected) return { problem: 'gone' };
    const { el } = kept;
    el.focus();
    if (el.isContentEditable) { const range = document.createRange(); range.selectNodeContents(el); const chosen = getSelection(); chosen.removeAllRanges(); chosen.addRange(range); } else if (el.select) el.select();
    const root = el.getRootNode();
    return { focused: root.activeElement === el || el.contains(root.activeElement) };
  }

  function choose(ref, option) {
    const kept = refs.get(ref);
    if (!kept || !kept.el.isConnected || kept.el.tagName !== 'SELECT') return { problem: 'gone' };
    const wanted = tidy(option, 60).toLowerCase();
    const found = [...kept.el.options].find((row) => tidy(row.label, 60).toLowerCase() === wanted) || [...kept.el.options].find((row) => row.value.toLowerCase() === wanted);
    if (!found) return { problem: 'no option' };
    kept.el.value = found.value;
    kept.el.dispatchEvent(new Event('input', { bubbles: true }));
    kept.el.dispatchEvent(new Event('change', { bubbles: true }));
    return { chosen: tidy(found.label, 60) };
  }

  // What a press on one of these would take with it: every filled-in thing in its form, or on the whole page when it has no form.
  // Whole values leave the page only to be hashed. A password's never does.
  function filled(ref) {
    const kept = refs.get(ref);
    if (!kept || !kept.el.isConnected) return { problem: 'gone' };
    const { el } = kept;
    const form = el.form || el.closest('form');
    const boxes = new Set((form || document).querySelectorAll('input,select,textarea,[contenteditable=""],[contenteditable="true"],[contenteditable="plaintext-only"],[role="textbox"]'));
    if (form) for (const box of form.elements) boxes.add(box);
    else for (const { el: read } of refs.values()) if (read.isConnected) boxes.add(read);
    const fields = [];
    for (const box of boxes) {
      if (box === el || box.type === 'hidden' || !shown(box, false)) continue;
      const row = describe(box);
      if (!['field', 'choice', 'tick', 'file'].includes(row.kind)) continue;
      const all = row.kind === 'tick' ? (row.on ? 'on' : '') : row.kind === 'file' ? [...box.files].map((file) => `${file.name} ${file.size} ${file.lastModified}`).join('\n') : box.isContentEditable ? box.innerText : 'value' in box ? box.value : '';
      if (all && all.trim()) fields.push({ kind: row.kind, name: row.name, autocomplete: row.autocomplete || '', all });
    }
    const submits = form && (el.type === 'submit' || el.type === 'image' || describe(el).kind === 'field');
    return { url: location.href, name: kept.name, to: submits ? new URL((el.hasAttribute('formaction') ? el : form).getAttribute(el.hasAttribute('formaction') ? 'formaction' : 'action') || '', document.baseURI).href : '', fields };
  }

  function scroll(where) {
    const step = innerHeight * 0.85;
    if (where === 'top') scrollTo({ top: 0, behavior: 'instant' });
    else if (where === 'bottom') scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' });
    else scrollBy({ top: where === 'up' ? -step : step, behavior: 'instant' });
    return { at: Math.round(scrollY), of: Math.max(0, document.documentElement.scrollHeight - innerHeight) };
  }

  // A thin line round the page and a label with Stop, so it's never a guess whether Chaser is there.
  function mark(state) {
    if (!state) { if (marker) marker.remove(); marker = null; return true; }
    if (!marker) {
      marker = document.createElement('div');
      marker.setAttribute('aria-hidden', 'true');
      marker.style.cssText = 'all:initial;position:fixed;inset:0;z-index:2147483647;pointer-events:none;';
      const root = marker.attachShadow({ mode: 'closed' });
      root.innerHTML = '<style>.edge{position:fixed;inset:0;border:3px solid var(--c)}.say{position:fixed;left:50%;bottom:18px;transform:translateX(-50%);display:flex;gap:12px;align-items:center;padding:8px 8px 8px 14px;border-radius:8px;background:#0d1320;color:#f4f1ea;font:500 14px/1.3 "Segoe UI Variable Text","Segoe UI",system-ui,sans-serif;box-shadow:0 0 0 1px #222d42,0 8px 28px #0009;pointer-events:auto}button{all:unset;cursor:pointer;padding:4px 12px;border-radius:6px;background:#141c2d;box-shadow:inset 0 0 0 1px #33415e;font:inherit}button:hover{box-shadow:inset 0 0 0 1px #ff4d6d;color:#ff4d6d}</style><div class="edge"></div><div class="say"><span></span><button type="button">Stop</button></div>';
      root.querySelector('button').addEventListener('click', (event) => { if (event.isTrusted) tell('stop'); });
      marker.said = root.querySelector('span');
      marker.box = root.querySelector('.say');
    }
    if (!marker.isConnected && document.documentElement) document.documentElement.append(marker);
    marker.style.setProperty('--c', state === 'waiting' || state === 'asking' ? '#f0b45a' : '#39e6d2');
    marker.said.textContent = state === 'waiting' ? 'Chaser is waiting for your yes' : state === 'asking' ? 'Chaser has a question for you' : state === 'yours' ? 'This page is yours. Chaser has paused' : 'Chaser is using this page';
    return true;
  }

  // The person's own press or key. Chaser's come between hands(true) and hands(false), and don't count.
  const person = (event) => { if (!acting && event.isTrusted && event.target !== marker) tell('person'); };
  addEventListener('pointerdown', person, true);
  addEventListener('keydown', person, true);

  globalThis.chaser = { read, locate, selectAll, choose, filled, scroll, mark, hands: (on) => { acting = on; return true; }, size: () => (document.body ? document.body.getElementsByTagName('*').length : 0), state: () => document.readyState };
  tell('ready');
})();
