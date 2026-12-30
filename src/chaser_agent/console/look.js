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

  let look = read(LOOK_KEY, { theme: 'auto', size: 'normal', motion: 'on' });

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

  // --- The stage. One Chaser, moved to wherever there's most room for it. It's the released picture in layers: the body, the
  // head, and what's on its visor (scripts/build_face.py cuts them). Moving a layer costs the graphics card a transform, so it can
  // blink and look about all day. A film plays only where Chaser is big and walking, and costs a decoder for as long as it does. ---

  const file = (name, kind) => `/assets/motion/${name}.${kind}`;
  const layer = (name) => `/console/face/${name}.webp`;
  const WALKS = new Set(['tracking', 'approved']);  // the two films where it moves its feet. In the rest it only stands
  const EYE = 'tracking';  // the one symbol that's an eye: what it opens to look at something
  let shown = '';
  let alive = true;  // whether a film may play just now: see `beat` in overlay.js
  let awake = true;  // whether anybody is there to move for
  let mood = 'idle';
  let stage = null;  // kept, because the scene it stands in comes off the page while a task is open
  let face = null;
  const box = () => (stage = stage || document.getElementById('stage'));
  const calm = () => CALM.matches || look.motion === 'off';
  const between01 = (low, high) => low + Math.random() * (high - low);
  const oneOf = (names) => names[Math.floor(Math.random() * names.length)];

  function build() {
    if (face || !box()) return face;
    const made = (tag, className) => { const node = document.createElement(tag); if (className) node.className = className; return node; };
    const picture = (name, className) => { const node = made('img', className); node.alt = ''; node.src = layer(name); return node; };
    const [rig, head, mouth] = [made('span', 'rig'), made('span', 'head'), made('span', 'mouth')];
    const [sign, eye] = [picture('dormant', 'sign'), picture(EYE, 'sign eye')];
    head.append(picture('head'), sign, eye, mouth);
    rig.append(picture('body'), head);
    box().append(rig);
    face = { rig, head, mouth, sign, eye };
    return face;
  }

  // One movement. Each starts and ends at rest, so any of them can follow any other.
  const EASE = 'cubic-bezier(.3, .1, .2, 1)';
  const move = (node, frames, ms, more) => (calm() || !awake || document.hidden ? null : node.animate(frames, { duration: ms, easing: EASE, ...more }));
  const looking = () => shown === EYE || face.rig.classList.contains('open');

  function blink(times) {
    if (!build()) return;
    const shut = [{ transform: 'scaleY(1)' }, { transform: 'scaleY(.06)', offset: 0.42 }, { transform: 'scaleY(.06)', offset: 0.55 }, { transform: 'scaleY(1)' }];
    for (const node of [face.sign, face.eye]) move(node, shut, 190, { iterations: times || 1, easing: 'ease-in-out' });
  }

  // The head turns, and what's on the visor goes further than the head does: that's what makes it a turn and not a slide.
  function glance(side, ms) {
    const turn = (share) => ({ transform: `translateX(${(side * 1.5 * share).toFixed(2)}%) rotate(${(side * 3.6 * share).toFixed(2)}deg)` });
    const slide = (share) => ({ translate: `${(side * 13 * share).toFixed(1)}% 0` });
    move(face.head, [turn(0), { ...turn(1), offset: 0.22 }, { ...turn(0.9), offset: 0.74 }, turn(0)], ms);
    for (const node of [face.sign, face.eye]) move(node, [slide(0), { ...slide(1), offset: 0.16 }, { ...slide(1), offset: 0.7 }, slide(0)], ms);
  }

  function talk(times, wide) {
    const open = wide || 0.75;
    move(face.mouth, [{ transform: 'rotate(5deg) scaleY(0)' }, { transform: `rotate(5deg) scaleY(${open})`, offset: 0.4 }, { transform: 'rotate(5deg) scaleY(.12)' }], 190, { iterations: times, easing: 'ease-in-out' });
  }

  let opened = 0;
  const DOES = {
    look: () => { const side = oneOf([-1, 1]); glance(side, between01(1500, 2300)); if (Math.random() < 0.4) setTimeout(() => blink(), 620); },
    tilt: () => move(face.head, [{ transform: 'none' }, { transform: `rotate(${oneOf([-6, 6])}deg) translateY(.6%)`, offset: 0.25, }, { transform: 'rotate(0deg)' }], 1500),
    nod: () => move(face.head, [{ transform: 'none' }, { transform: 'translateY(1.7%) rotate(1.5deg)', offset: 0.3 }, { transform: 'translateY(-.5%)', offset: 0.62 }, { transform: 'none' }], 760),
    mutter: () => { talk(3 + Math.floor(Math.random() * 3), 0.55); move(face.head, [{ transform: 'none' }, { transform: 'rotate(-2deg)', offset: 0.4 }, { transform: 'none' }], 900); },
    laugh: () => { talk(5, 1); move(face.head, [{ transform: 'none' }, { transform: 'translateY(-1.4%) rotate(-3deg)', offset: 0.25 }, { transform: 'translateY(.8%) rotate(2deg)', offset: 0.6 }, { transform: 'none' }], 460, { iterations: 2 }); blink(); },
    // At rest its eye is shut. Now and then it opens it, looks one way and the other, blinks and settles again.
    peek: () => {
      if (looking()) { DOES.look(); return; }
      clearTimeout(opened);
      face.rig.classList.add('open');
      const side = oneOf([-1, 1]);
      setTimeout(() => glance(side, 1300), 420);
      setTimeout(() => blink(oneOf([1, 1, 2])), 1500);
      setTimeout(() => glance(-side, 1300), 2000);
      opened = setTimeout(() => { blink(); setTimeout(() => face.rig.classList.remove('open'), 90); }, 3700);
    },
  };

  // [what it might do, the shortest and longest wait before the next, in seconds]. Quiet at rest, livelier while something's going on.
  const LIFE = {
    idle: [['peek', 'peek', 'peek', 'tilt', 'mutter'], 6, 14], working: [['look', 'look', 'nod', 'tilt', 'mutter'], 5, 11], listening: [['tilt', 'nod'], 3, 6],
    speaking: [['nod', 'tilt', 'look'], 2, 5], other: [['look', 'tilt'], 9, 18],
  };
  const lifeOf = () => LIFE[mood] || LIFE[{ reading: 'working', opening: 'listening', done: 'idle', noted: 'idle', shown: 'listening' }[mood]] || LIFE.other;
  let next = 0;
  let nextBlink = 0;
  function stir() {
    clearTimeout(next);
    clearTimeout(nextBlink);
    if (calm() || !awake || document.hidden || !build()) return;
    const [does, low, high] = lifeOf();
    next = setTimeout(() => { DOES[oneOf(does)](); stir(); }, between01(low, high) * 1000);
    const lids = () => { nextBlink = setTimeout(() => { if (looking() || mood !== 'idle') blink(Math.random() < 0.16 ? 2 : 1); lids(); }, between01(2.8, 6.8) * 1000); };
    lids();
  }

  function show(name, again) {
    if (name === shown && !again) return;
    const change = shown && name !== shown;
    shown = name;
    box().querySelector(':scope > img').src = file(name, 'png');  // what's there if the layers can't load
    box().dataset.state = name;
    if (build()) {
      clearTimeout(opened);
      face.rig.classList.remove('open');
      // A new symbol comes in on a blink.
      if (change) blink();
      setTimeout(() => { face.sign.src = layer(shown); }, change && !calm() ? 85 : 0);
    }
    walk();
  }

  // Walking, on film, where Chaser is big enough to have feet.
  function walk() {
    const film = box().querySelector('video');
    const on = () => box().parentNode && box().parentNode.id !== 'toggle' && alive && WALKS.has(shown) && !calm() && !document.hidden;
    if (!on()) { film.classList.remove('on'); film.pause(); return; }
    if (!film.src.endsWith(file(shown, 'mp4'))) { film.classList.remove('on'); film.src = file(shown, 'mp4'); }
    film.play().then(() => { if (on()) film.classList.add('on'); else film.pause(); }, () => {});
  }

  function live(on) { if (on !== alive) { alive = on; walk(); } }

  function place(host) {
    if (!box() || box().parentNode === host) return;
    host.prepend(box());  // taking a film out of the page pauses it
    walk();
  }

  document.addEventListener('visibilitychange', () => { walk(); stir(); });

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
    stir();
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
    set(value) { look = { ...look, ...value }; keep(LOOK_KEY, look); paint(); show(shown || 'dormant', true); stir(); },
    stage: {
      show, place, live, calm,
      // What it's doing decides how lively it is. The same mood again changes nothing, so its next move still comes when it was going to.
      mood(name) { if (name !== mood) { mood = name; stir(); } },
      awake(on) { if (on !== awake) { awake = on; stir(); } },
      do(name) { if (build() && !calm()) DOES[name](); },
    },
    sides: { rightOpen: () => sides.right !== 'hidden', reset: () => settle({ left: 'full', leftWidth: LEFT.base, right: 'full', rightWidth: RIGHT.base }), watch: (act) => watching.push(act) },
  };
})();
