// The look, Chaser's own stage and the two side panels. Loaded first, before the page draws, so your theme is there from
// the first frame. Choices are kept by this window: nothing here is sent anywhere.
(() => {
  const root = document.documentElement;
  const LOOK_KEY = 'chaser-look';
  const SIDES_KEY = 'chaser-sides';
  const NIGHT = window.matchMedia('(prefers-color-scheme: dark)');
  const CALM = window.matchMedia('(prefers-reduced-motion: reduce)');
  // [id, name, a dark canvas?, canvas, frame, accent, second colour]. The last four only paint the picture in Settings; look.css has the real theme.
  const THEMES = [
    ['grove', 'Grove', false, '#f6f1e5', '#123b31', '#0b6b57', '#d5481f'], ['clay', 'Clay', false, '#fbece2', '#672012', '#ab3416', '#0d6d72'], ['iris', 'Iris', false, '#f2edfb', '#3b2480', '#5a34c6', '#c22e6c'],
    ['grove-night', 'Grove at night', true, '#15241f', '#0d3329', '#a4f2c9', '#ff9d73'], ['ember', 'Ember', true, '#211512', '#4a1d14', '#ffb066', '#ff8a6a'],
    ['orchid', 'Orchid', true, '#20162a', '#461d59', '#f3abe0', '#ffbf7d'], ['lime', 'Lime', true, '#1b1c18', '#d7f36b', '#d7f36b', '#ff9a6b'],
  ];

  function read(key, fallback) { try { return { ...fallback, ...JSON.parse(localStorage.getItem(key) || '{}') }; } catch (_) { return { ...fallback }; } }
  function keep(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* It lasts until this closes. */ } }

  // --- Theme, text size and motion. ---

  let look = read(LOOK_KEY, { theme: 'grove', size: 'normal', motion: 'on' });

  function paint() {
    const wanted = look.theme === 'auto' ? (NIGHT.matches ? 'grove-night' : 'grove') : look.theme;
    const theme = THEMES.find(([id]) => id === wanted) || THEMES[0];
    root.dataset.theme = theme[0];
    root.dataset.ground = theme[2] ? 'dark' : 'light';
    root.dataset.size = look.size;
    root.dataset.motion = look.motion === 'off' ? 'still' : 'on';
  }
  paint();
  NIGHT.addEventListener('change', paint);

  function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', `#i-${name}`);
    svg.append(use);
    return svg;
  }

  // --- The stage. One Chaser, moved to wherever there's most room for it. Each state is a loop from the released set;
  // the next one fades in over the last, and only the one you can see is playing. ---

  const file = (name, kind) => `/assets/motion/${name}.${kind}`;
  let shown = '';
  let front = 0;
  let change = 0;
  let frozen = false;
  let stage = null;  // kept, because the scene it stands in comes off the page while a task is open
  const box = () => (stage = stage || document.getElementById('stage'));
  const films = () => [...box().querySelectorAll('video')];
  const calm = () => frozen || CALM.matches || look.motion === 'off';

  function show(name, again) {
    if (name === shown && !again) return;
    shown = name;
    const mine = change += 1;
    const [still, pair] = [box().querySelector('img'), films()];
    still.src = file(name, 'png');
    box().dataset.state = name;
    if (calm()) { for (const film of pair) { film.classList.remove('on'); film.pause(); } return; }
    const next = pair[1 - front];
    const last = pair[front];
    next.onloadeddata = () => {
      if (mine !== change) return;
      play(next);  // moving the stage pauses a film that was still loading
      front = 1 - front;
      next.classList.add('on');
      last.classList.remove('on');
      setTimeout(() => { if (mine === change) last.pause(); }, 600);
    };
    next.src = file(name, 'mp4');
    play(next);
  }

  function play(film) { if (!document.hidden && !calm()) film.play().catch(() => {}); }

  function place(host) {
    if (!box() || box().parentNode === host) return;
    host.prepend(box());  // taking a film out of the page pauses it
    for (const film of films()) if (film.classList.contains('on')) play(film);
  }

  document.addEventListener('visibilitychange', () => { for (const film of films()) if (document.hidden) film.pause(); else if (film.classList.contains('on')) play(film); });

  // --- The side panels: full, icons only or hidden. Drag the edge, press the button, or use the keys. The sizes and the
  // points where it snaps are Personal Command's, so it feels the same in both. ---

  const LEFT = { min: 176, max: 360, rail: 64, base: 248 };
  const RIGHT = { min: 260, max: 560, base: 328 };
  const ROOM = 440;  // the least the middle is ever left with
  let sides = read(SIDES_KEY, { left: 'full', leftWidth: LEFT.base, leftLast: 'full', right: 'full', rightWidth: RIGHT.base });
  const watching = [];
  const between = (value, low, high) => Math.max(low, Math.min(high, Math.round(Number(value) || low)));
  const leftSize = () => (sides.left === 'hidden' ? 0 : sides.left === 'icons' ? LEFT.rail : between(sides.leftWidth, LEFT.min, LEFT.max));
  const rightSize = () => (sides.right === 'hidden' ? 0 : between(Math.min(sides.rightWidth, window.innerWidth - leftSize() - ROOM), RIGHT.min, RIGHT.max));

  function settle(change2) {
    sides = { ...sides, ...change2 };
    keep(SIDES_KEY, sides);
    draw();
  }

  function draw() {
    if (!document.body) return;
    document.body.dataset.left = sides.left;
    document.body.dataset.right = sides.right;
    root.style.setProperty('--left', `${leftSize()}px`);
    root.style.setProperty('--right', `${rightSize()}px`);
    for (const [side, size, limits] of [['left', leftSize(), LEFT], ['right', rightSize(), RIGHT]]) {
      const grip = document.querySelector(`.grip-${side}`);
      if (grip) { grip.setAttribute('aria-valuenow', String(size)); grip.setAttribute('aria-valuemin', '0'); grip.setAttribute('aria-valuemax', String(limits.max)); }
      const press = document.getElementById(`${side}-toggle`);
      if (!press) continue;
      const words = `${sides[side] === 'hidden' ? 'Show' : 'Hide'} the ${side === 'left' ? 'menu (Ctrl+B)' : 'task panel (Ctrl+J)'}`;
      press.setAttribute('aria-label', words);
      press.title = words;
      press.setAttribute('aria-expanded', String(sides[side] !== 'hidden'));
    }
    for (const act of watching) act();
  }

  const flip = (side) => (side === 'left'
    ? settle(sides.left === 'hidden' ? { left: sides.leftLast } : { left: 'hidden', leftLast: sides.left })
    : settle({ right: sides.right === 'hidden' ? 'full' : 'hidden' }));

  function drag(side, x) {
    if (side === 'left') {
      if (x < 36) settle({ left: 'hidden', leftLast: sides.left === 'hidden' ? sides.leftLast : sides.left });
      else if (x < 128) settle({ left: 'icons' });
      else settle({ left: 'full', leftWidth: between(x, LEFT.min, LEFT.max) });
    } else {
      const width = window.innerWidth - x;
      settle(width < 150 ? { right: 'hidden' } : { right: 'full', rightWidth: between(width, RIGHT.min, RIGHT.max) });
    }
  }

  function grip(side) {
    const node = document.createElement('div');
    node.className = `grip grip-${side}`;
    node.tabIndex = 0;
    node.setAttribute('role', 'separator');
    node.setAttribute('aria-orientation', 'vertical');
    node.setAttribute('aria-label', side === 'left' ? 'Resize the menu' : 'Resize the task panel');
    node.title = 'Drag to resize. Double-click for the usual size.';
    node.addEventListener('pointerdown', (event) => {
      if (event.button) return;
      node.setPointerCapture(event.pointerId);
      document.body.classList.add('resizing');
      event.preventDefault();
    });
    node.addEventListener('pointermove', (event) => { if (node.hasPointerCapture(event.pointerId)) drag(side, event.clientX); });
    for (const done of ['pointerup', 'pointercancel', 'lostpointercapture']) node.addEventListener(done, () => document.body.classList.remove('resizing'));
    node.addEventListener('dblclick', () => settle(side === 'left' ? { left: 'full', leftWidth: LEFT.base } : { right: 'full', rightWidth: RIGHT.base }));
    node.addEventListener('keydown', (event) => {
      const step = { ArrowLeft: -16, ArrowRight: 16 }[event.key];
      if (!step) return;
      event.preventDefault();
      drag(side, side === 'left' ? leftSize() + step : window.innerWidth - rightSize() + step);
    });
    return node;
  }

  // The button's own picture: a page whose side fills, thins or empties with the panel.
  function mark(side) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    for (const [name, x, width] of [['page', 3.5, 17], ['fill', side === 'left' ? 3.5 : 13.5, 7]]) {
      const shape = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      for (const [key, value] of Object.entries({ class: name, x, y: 5, width, height: 14, rx: 2 })) shape.setAttribute(key, String(value));
      svg.append(shape);
    }
    return svg;
  }

  document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('hud').append(grip('left'), grip('right'));
    for (const side of ['left', 'right']) {
      const press = document.getElementById(`${side}-toggle`);
      press.classList.add('ghost');
      press.append(mark(side));
      press.addEventListener('click', () => flip(side));
    }
    draw();
  });
  window.addEventListener('resize', draw);
  document.addEventListener('keydown', (event) => {
    if (!event.ctrlKey || event.altKey || event.shiftKey || event.metaKey || document.body.dataset.level !== 'full') return;
    const side = event.key === '\\' || event.key.toLowerCase() === 'b' ? 'left' : event.key.toLowerCase() === 'j' ? 'right' : '';
    if (side) { event.preventDefault(); flip(side); }
  });

  window.chaserLook = {
    icon, THEMES,
    get: () => ({ ...look }),
    set(value) { look = { ...look, ...value }; keep(LOOK_KEY, look); paint(); show(shown || 'dormant', true); },
    stage: { show, place, freeze(on) { if (on !== frozen) { frozen = on; show(shown || 'dormant', true); } } },
    sides: { rightOpen: () => sides.right !== 'hidden', reset: () => settle({ left: 'full', leftWidth: LEFT.base, right: 'full', rightWidth: RIGHT.base }), watch: (act) => watching.push(act) },
  };
})();
