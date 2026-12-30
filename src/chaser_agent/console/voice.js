// Talking to Chaser, and Chaser answering aloud. This page records only while you hold the keys (or after you press
// the microphone), sends the sound to the service on this computer, and shows what it heard before it does anything
// with it. Your voice can start work or answer a question. It can never say yes to an action.
//
// The same file is the small recorder the browser runs on its sound thread: it only turns sound into numbers.
if (typeof registerProcessor === 'function') {
  registerProcessor('chaser-ears', class extends AudioWorkletProcessor {
    constructor() {
      super();
      this.done = false;
      this.port.onmessage = () => { this.done = true; };
    }

    process(inputs) {
      const heard = inputs[0] && inputs[0][0];
      if (heard && heard.length) this.port.postMessage(heard.slice(0));
      return !this.done;
    }
  });
} else {
  (() => {
    const $ = (id) => document.getElementById(id);
    const { el, button, oneOf } = window.chaserPanel;
    const RATE = 16000;
    const TAP_MS = 320;  // shorter than this is a tap, not a hold
    const AGAIN_MS = 500;  // a second tap within this keeps listening, hands free
    const NEW_ENOUGH_MS = 20000;
    const OPEN_MS = 20000;  // a microphone that hasn't opened by now is treated as stuck
    const VOICE_KEY = 'chaser-voice';
    const WAVE = 34;  // how many bars of your voice the wave shows
    const wave = Array.from({ length: WAVE }, () => { const bar = el('i'); $('wave').append(bar); return bar; });

    let hud = null;
    let ears = null;  // what the service can listen and speak with
    let state = 'off';  // off, opening, listening, reading, shown
    let locked = false;
    let downAt = 0;
    let tapAt = 0;
    let tapped = false;  // tapped once, and waiting to see whether it's twice
    let sound = null;  // the open microphone
    let words = '';
    let timer = 0;
    let limit = 0;
    let turn = 0;  // goes up each time, so a slow answer to an earlier try is dropped
    const asked = new Set();  // tasks started or answered by voice
    let playing = null;
    let practice = null;  // set while someone's trying the keys in Settings: what's heard is shown there and never sent
    const stage = (name, text) => { if (practice) practice(name, text || ''); };
    let deaf = false;  // while new keys are being chosen, pressing them only chooses them

    // Each word arrives by itself. The ones it's still guessing at are fainter, and change in place if it thinks again.
    function write(sure, maybe) {
      const split = (text) => String(text || '').split(/\s+/).filter(Boolean);
      const firm = split(sure);
      const all = [...firm, ...split(maybe)];
      document.body.toggleAttribute('data-words', all.length > 0);
      for (const box of document.querySelectorAll('.live-words')) {
        while (box.children.length > all.length) box.lastChild.remove();
        all.forEach((word, place) => {
          let node = box.children[place];
          if (!node) { node = document.createElement('span'); box.append(node); }
          if (node.textContent !== word) node.textContent = word;
          node.className = place < firm.length ? '' : 'guess';
        });
        box.scrollTop = box.scrollHeight;
      }
      return all.length;
    }

    // Small, Chaser opens up as soon as there's a word to show. The strip has room for them already.
    function live(sure, maybe) { if (state === 'listening' && write(sure, maybe) && !practice && hud.small()) hud.peek(true); }

    const chord = () => ((ears && ears.keys) || '').split('+').map((key) => (key === 'Win' ? 'Windows' : key)).join(' + ');

    // Your talk keys, drawn beside Chaser. They light the moment both are down, fill while the microphone opens, and are full once it can
    // hear you, so an empty key is never shown as listening. Hands free, there's nothing to hold, so they go.
    const drawn = [el('span', 'held-keys'), el('span', 'held-keys')];
    function drawKeys() { if (hud && hud.keycaps && ears && ears.keys) for (const box of drawn) box.replaceChildren(hud.keycaps(ears.keys.split('+'))); }
    function keysNow(name) { if (name) document.body.dataset.keys = name; else document.body.removeAttribute('data-keys'); if (name) window.chaserOverlay.stir(); }

    // `doing` is what Chaser's picture shows at every size: opening, listening, reading or shown.
    function show(name, line, tone) {
      if (locked || !(state === 'opening' || state === 'listening')) keysNow('');
      hud.top({ state: name, now: line, tone: tone || 'live', doing: state, hint: state !== 'listening' ? '' : locked ? 'Press the tick to finish' : 'Let go to finish', motion: state === 'reading' ? 'compiling' : state === 'shown' ? 'approved' : 'tracking' });
      $('mic').classList.toggle('on', state === 'listening');
      $('talk-cancel').hidden = false;
      $('talk-done').hidden = !(state === 'shown' || (state === 'listening' && locked));
      const words2 = state === 'shown' ? 'Send it' : 'Done talking';
      $('talk-done').setAttribute('aria-label', words2);
      $('talk-done').title = words2;
      stage(state);
    }

    // Something short to say when nobody's talking. Small, Chaser opens up to say it and goes back.
    function mention(line, ms) {
      hud.top(line);
      hud.peek(true);
      clearTimeout(timer);
      timer = setTimeout(() => { if (state === 'off') { hud.top(null); hud.peek(false); } }, ms);
    }

    function off(keep) {
      state = 'off';
      locked = tapped = false;
      clearTimeout(timer);
      clearTimeout(limit);
      cancelAnimationFrame(drawing);
      level = 0;
      document.body.style.setProperty('--level', '0');
      $('mic').classList.remove('on');
      $('talk-cancel').hidden = true;
      $('talk-done').hidden = true;
      keysNow('');
      if (!keep) { hud.top(null); hud.peek(false); }
      hud.talking(false);
      hud.ears(false);
      write('');
      stage('off');
    }

    function fail(message, title) { off(true); mention({ state: title || 'Didn\'t catch that', now: message, tone: 'blocked', doing: 'blocked', motion: 'uncertain' }, 6000); stage('fail', message); }

    // The sound thread takes a moment to start, so it's made once and kept asleep. It holds no microphone, and hears
    // nothing until one is opened. Without this the first word would be lost.
    let thread = null;
    function warm() {
      if (!thread) {
        // Listing the microphones starts the browser's sound service without opening one. Cold, it can take most of a minute on a busy computer.
        if (navigator.mediaDevices) navigator.mediaDevices.enumerateDevices().catch(() => {});
        thread = (async () => {
          const context = new AudioContext({ sinkId: { type: 'none' } });  // it only listens, so it needs no speakers
          await context.audioWorklet.addModule('/console/voice.js');
          if (state === 'off') await context.suspend();
          return context;
        })();
        thread.catch(() => { thread = null; });
      }
      return thread;
    }

    // Opens the microphone, or says why not. It always gives an answer, so nobody is left looking at "One moment".
    async function open(tuned) {
      const work = opened(tuned);
      let late = 0;
      const slow = new Promise((_, reject) => { late = setTimeout(() => reject(new Error('slow')), OPEN_MS); });
      try { return await Promise.race([work, slow]); } catch (error) {
        work.then(shut, () => {});  // if it opens after all, close it again
        if (error.message === 'slow' && thread) { thread.then((context) => context.close()).catch(() => {}); thread = null; }
        throw error;
      } finally { clearTimeout(late); }
    }

    const why = (error) => (error.name === 'NotAllowedError' ? 'The microphone is off for Chaser. Turn it on in Windows Settings, Privacy, Microphone.'
      : error.message === 'slow' ? 'The microphone took too long to open. Try again.' : 'No microphone could be opened.');

    async function opened(tuned) {
      const found = { parts: [], size: 0, rate: 0, stream: null, source: null, node: null };
      const soon = warm();
      try {
        found.stream = await navigator.mediaDevices.getUserMedia({ audio: tuned ? { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } : true });
        const context = await soon;
        await context.resume();
        found.rate = context.sampleRate;
        found.node = new AudioWorkletNode(context, 'chaser-ears', { numberOfOutputs: 0 });
        found.source = context.createMediaStreamSource(found.stream);
        found.source.connect(found.node);
        // Open isn't the same as hearing: it's only listening once sound arrives, or your first word would go missing.
        await new Promise((heard, reject) => {
          const late = setTimeout(() => reject(new Error('slow')), OPEN_MS);
          found.node.port.onmessage = (event) => { found.parts.push(event.data); found.size += event.data.length; clearTimeout(late); heard(); };
        });
        return found;
      } catch (error) { shut(found); throw error; }
    }

    // How long the microphone took, as a number and nothing else, so a slow one can be seen. `down` is when the keys went down, by the window's clock.
    function took(ms, down) { if (window.chrome && window.chrome.webview) window.chrome.webview.postMessage({ type: 'heard', ms: Math.round(ms), down: down === undefined ? -1 : Math.round(down) }); }

    async function listen(down) {
      const mine = turn += 1;
      const from = performance.now();
      quiet();
      clearTimeout(timer);
      state = 'opening';
      hud.talking(true);
      show('One moment', 'Opening the microphone');
      timer = setTimeout(() => { if (mine === turn && state === 'opening') { show('One moment', 'Still opening the microphone. This computer is busy'); hud.peek(true); } }, 3000);
      let found;
      try { found = await open(true); } catch (error) {
        if (mine === turn) fail(why(error), 'Can\'t hear you');
        return;
      }
      if (mine !== turn || state !== 'opening') { shut(found); return; }
      took(performance.now() - from, down);
      found.node.port.onmessage = (event) => {
        found.parts.push(event.data);
        found.size += event.data.length;
        let sum = 0;
        for (const value of event.data) sum += value * value;
        meter(Math.sqrt(sum / event.data.length));
      };
      clearTimeout(timer);
      sound = found;
      state = 'listening';
      hud.peek(false);
      write('');
      hud.ears(true);
      say();
      draw();
      limit = setTimeout(finish, ((ears && ears.longest) || 120) * 1000);
      if (!downAt && !locked && !tapped) finish();  // let go while it was opening. After a tap it waits for the second one
    }

    const say = () => show('Listening', locked ? `Hands free. Press ${chord() || 'the microphone'} once when you're done, or Esc to cancel` : 'Let go when you\'re done, or Esc to cancel');

    let level = 0;
    let heardNow = 0;
    let drawing = 0;
    let steppedAt = 0;
    const past = Array(WAVE).fill(0);
    // The loudest sound since the last frame. What you see is what the microphone hears, so a dead one looks dead.
    function meter(loud) { heardNow = Math.max(heardNow, Math.min(1, loud * 9)); }
    function draw(at) {
      if (state !== 'listening') return;
      drawing = requestAnimationFrame(draw);
      level = Math.max(heardNow, level * 0.88);
      document.body.style.setProperty('--level', level.toFixed(3));
      for (const bars of document.querySelectorAll('.signal')) [...bars.querySelectorAll('i')].forEach((bar, place) => bar.style.setProperty('--v', String(Math.min(1, level * [0.5, 0.8, 1, 0.75, 0.45][place]))));
      if (!at || at - steppedAt < 55) return;
      steppedAt = at;
      past.push(level);
      past.shift();
      heardNow = 0;
      wave.forEach((bar, place) => bar.style.setProperty('--v', past[place].toFixed(3)));
    }

    function shut(found) {
      if (!found) return;
      if (found.stream) for (const track of found.stream.getTracks()) track.stop();
      if (found.source) found.source.disconnect();
      if (found.node) { found.node.port.onmessage = null; found.node.port.postMessage('done'); }
      // Back to sleep, unless you've already pressed again.
      if (thread) thread.then((context) => (state === 'opening' || state === 'listening' ? null : context.suspend())).catch(() => {});
    }

    // 16 kHz, one channel, 16-bit: what every listener here takes. Averaging each step also keeps out the high notes.
    function wav(parts, size, rate) {
      const all = new Float32Array(size);
      let at = 0;
      for (const part of parts) { all.set(part, at); at += part.length; }
      const step = rate / RATE;
      const count = Math.floor(size / step);
      const bytes = new DataView(new ArrayBuffer(44 + count * 2));
      const text = (offset, value) => { for (let i = 0; i < value.length; i += 1) bytes.setUint8(offset + i, value.charCodeAt(i)); };
      text(0, 'RIFF'); bytes.setUint32(4, 36 + count * 2, true); text(8, 'WAVEfmt '); bytes.setUint32(16, 16, true); bytes.setUint16(20, 1, true); bytes.setUint16(22, 1, true);
      bytes.setUint32(24, RATE, true); bytes.setUint32(28, RATE * 2, true); bytes.setUint16(32, 2, true); bytes.setUint16(34, 16, true); text(36, 'data'); bytes.setUint32(40, count * 2, true);
      for (let i = 0; i < count; i += 1) {
        const from = Math.floor(i * step);
        const to = Math.max(from + 1, Math.min(size, Math.floor((i + 1) * step)));
        let sum = 0;
        for (let j = from; j < to; j += 1) sum += all[j];
        bytes.setInt16(44 + i * 2, Math.max(-1, Math.min(1, sum / (to - from))) * 32767, true);
      }
      return new Uint8Array(bytes.buffer);
    }

    function base64(bytes) {
      let text = '';
      for (let at = 0; at < bytes.length; at += 32768) text += String.fromCharCode(...bytes.subarray(at, at + 32768));
      return btoa(text);
    }

    async function finish() {
      if (state !== 'listening') return;
      const mine = turn;
      const take = sound;
      sound = null;
      clearTimeout(limit);
      state = 'reading';
      hud.ears(false);
      show('Working out what you said', 'On this computer');
      shut(take);
      try {
        const heard = await hud.api('/v1/agent/voice/hear', { sound: base64(wav(take.parts, take.size, take.rate)) });
        if (mine !== turn) return;
        confirm(heard.text);
      } catch (error) { if (mine === turn) fail(error.message); }
    }

    // What it heard stays up long enough to read. Doing nothing sends it.
    function confirm(text) {
      if (practice) { off(); stage('heard', text); return; }
      words = text;
      state = 'shown';
      write('');
      hud.peek(true);
      // Pointed at something, your words are for it. So you see both together, and nothing goes until you press.
      const at = hud.pointed();
      const wait = at ? 0 : ears && ears.send_after;
      show(at ? 'Press the tick to send' : wait ? 'About to send' : 'Press Enter to send', at ? `${at.lead || `To ${at.to}`}${at.to === at.name ? '' : `, about ${at.name}`}: “${text}”` : `“${text}”`);
      if (hud.asking() === 'approval') { edit('Your voice can\'t say yes to an action. Press Yes or No on the card, or send this afterwards.'); return; }
      if (wait) timer = setTimeout(send, wait * 1000 + Math.min(4000, text.length * 18));
    }

    function send() {
      if (state !== 'shown') return;
      const text = words;
      off(true);
      hud.top({ state: 'Sending', now: `“${text}”`, tone: 'live', doing: 'reading', motion: 'compiling' });
      // What it says next is what really happened to them.
      hud.tell(text, true).then((id) => {
        if (state !== 'off') { if (id && id !== 'kept' && id !== 'unsure') asked.add(id); return; }
        const note = $('notice').textContent;
        if (id === 'kept') { mention({ state: 'Noted', now: note || text, tone: 'done', motion: 'approved' }, 6000); return; }
        if (id === 'unsure') { mention({ state: 'Not sure it went', now: 'It may have arrived, so look there first', tone: 'idle', doing: 'unsure', motion: 'uncertain' }, 7000); return; }
        if (id) { asked.add(id); mention({ state: 'On it', now: `“${text}”`, tone: 'live', motion: 'tracking' }, 1800); return; }
        if (!$('input').value.trim()) $('input').value = text;  // your words are never lost
        mention({ state: 'Not sent', now: note || 'Your words are in the box. Open Chaser to try again', tone: 'blocked', motion: 'uncertain' }, 7000);
      });
    }

    function edit(note) {
      const text = words;
      off();
      hud.fill(text, note);
    }

    function cancel() {
      if (state === 'off') { quiet(); return; }
      turn += 1;
      shut(sound);
      sound = null;
      off();
    }

    // --- The keys: hold to talk, or tap twice to keep listening. ---

    // `now` is when the keys moved, by the window's own clock. Opening a microphone can hold this page up for longer than a tap lasts.
    function talk(what, now = performance.now()) {
      if (deaf) return;
      if (what === 'near') { if (state === 'off') keysNow('near'); return; }
      if (what === 'far') { if (state === 'off') keysNow(''); return; }
      if (what === 'cancel') { cancel(); return; }
      if (what === 'down') {
        downAt = now;
        keysNow('held');
        if (state === 'listening' && locked) { finish(); downAt = 0; return; }
        if (state === 'shown') { send(); downAt = 0; return; }
        if (state === 'off') listen(now);
        return;
      }
      if (!downAt) return;
      const held = now - downAt;
      downAt = 0;
      if (held >= TAP_MS) { finish(); return; }
      if (now - tapAt < AGAIN_MS + TAP_MS) { locked = true; tapped = false; tapAt = 0; if (state === 'listening') say(); return; }
      tapAt = now;
      tapped = true;
      setTimeout(() => { tapped = false; if (!locked && !downAt && (state === 'listening' || state === 'opening')) { cancel(); mention({ state: 'Hold to talk', now: `Hold ${chord()} while you speak, or tap twice to keep listening`, tone: 'live' }, 4000); } }, AGAIN_MS);
    }

    // You're holding the keys and nothing happens, because another key is down as well. Say which, or they'd just look dead.
    function inTheWay(key) {
      if (deaf || state !== 'off') return;
      const line = `${key} is down too, so ${chord()} can't start. Let go of everything and try again. If you aren't touching it, that key is stuck`;
      mention({ state: 'Another key is down', now: line, tone: 'blocked', doing: 'blocked', motion: 'uncertain' }, 7000);
      stage('fail', `${line}.`);
    }

    function press() {
      if (state === 'listening') { finish(); return; }
      if (state !== 'off') { cancel(); return; }
      locked = true;
      listen();
    }

    // The microphone on the bar works both ways: press it and talk, or hold it while you talk.
    function barMic(event) {
      if (event.button) return;
      if (state !== 'off') { press(); return; }
      const from = event.timeStamp;
      downAt = from;
      listen();
      window.addEventListener('pointerup', (up) => {
        downAt = 0;
        if (state !== 'listening' && state !== 'opening') return;
        if (up.timeStamp - from >= TAP_MS) { if (state === 'listening') finish(); return; }
        locked = true;
        if (state === 'listening') say();
      }, { once: true });
    }

    // --- Speaking. The voices Windows already has, or a program you named. ---

    const plain = (text) => String(text).replace(/```[\s\S]*?```/g, ' ').replace(/\[([^\]]+)\]\([^)]+\)/g, '$1').replace(/https?:\/\/\S+/g, 'a link').replace(/[*_`#>|]+/g, ' ').replace(/\s+/g, ' ').trim();
    // Only voices on this computer: the others send every word to someone's server.
    const voices = () => ('speechSynthesis' in window ? speechSynthesis.getVoices().filter((voice) => voice.localService) : []);

    function shorten(text) {
      const flat = plain(text);
      if (flat.length <= 900) return flat;
      const cut = flat.slice(0, 900);
      const end = Math.max(cut.lastIndexOf('. '), cut.lastIndexOf('? '), cut.lastIndexOf('! '));
      return `${end > 200 ? cut.slice(0, end + 1) : cut} The rest is on screen.`;
    }

    function quiet() {
      if ('speechSynthesis' in window) speechSynthesis.cancel();
      if (playing) { playing.pause(); URL.revokeObjectURL(playing.src); playing = null; }
      hush();
    }

    // While Chaser talks, the words show as it reaches them and its ring sends rings outwards. Pressing it, or the talk keys, stops it.
    let telling = 0;
    let beat = 0;
    function reach(text, at) {
      if (state !== 'off') return;
      const from = text.lastIndexOf(' ', Math.max(0, at - 1)) + 1;
      const end = text.indexOf(' ', at);
      write(text.slice(0, end < 0 ? text.length : end), end < 0 ? '' : text.slice(end).trim().split(' ').slice(0, 5).join(' '));
      if (from < text.length) { document.body.style.setProperty('--level', '.9'); clearTimeout(beat); beat = setTimeout(() => document.body.style.setProperty('--level', '.25'), 130); }
    }
    function aloud(text) {
      telling += 1;
      clearTimeout(timer);
      hud.top({ state: 'Talking', now: 'Press Chaser to stop it', tone: 'live', doing: 'speaking', hint: 'Press to stop', motion: 'tracking' });
      hud.peek(true);
      reach(text, 0);
      return telling;
    }
    function hush(mine) {
      if (!telling || (mine && mine !== telling)) return;
      telling = 0;
      clearTimeout(beat);
      if (state !== 'off') return;
      document.body.style.setProperty('--level', '0');
      write('');
      hud.top(null);
      hud.peek(false);
    }

    async function speak(text) {
      quiet();
      const spoken = shorten(text);
      if (!spoken) return;
      if (ears && ears.own_voice) {
        const track = new Audio(URL.createObjectURL(await hud.sound('/v1/agent/voice/say', { text: spoken })));
        playing = track;
        const mine = aloud(spoken);
        track.addEventListener('timeupdate', () => { if (mine === telling && track.duration) reach(spoken, Math.floor((track.currentTime / track.duration) * spoken.length)); });
        track.addEventListener('ended', () => hush(mine));
        try { await track.play(); } catch (error) { hush(mine); throw error; }
        return;
      }
      const line = new SpeechSynthesisUtterance(spoken);
      let chosen = '';
      try { chosen = localStorage.getItem(VOICE_KEY) || ''; } catch (_) { /* The first voice will do. */ }
      const found = voices();
      line.voice = found.find((voice) => voice.name === chosen) || found.find((voice) => voice.default) || found[0] || null;
      if (!line.voice) throw new Error('Windows has no voice installed on this computer.');
      const mine = aloud(spoken);
      line.onboundary = (event) => { if (mine === telling) reach(spoken, event.charIndex); };
      line.onend = line.onerror = () => hush(mine);
      speechSynthesis.speak(line);
    }

    function finished(id, text, at) {
      const wanted = ears && (ears.speaks === 'always' || (ears.speaks === 'asked' && asked.has(id)));
      const fresh = text && Date.now() - Date.parse(at) < NEW_ENOUGH_MS && state === 'off';
      asked.delete(id);  // small or resting, the strip says it's done
      if (wanted && fresh) speak(text).catch(() => {});
    }

    // --- Settings. ---

    function settings(body, setup) {
      body.append(el('h3', '', 'Talking to Chaser'));
      if (!ears) { body.append(el('p', 'hint', 'Loading…')); return; }
      body.append(el('p', 'hint', `Hold ${chord() || 'the talk keys'} in any app and speak. Chaser's picture lights up and moves with your voice while it's listening. Tap the keys twice to keep listening, and press Esc to cancel. You see what Chaser heard before it's sent.`));
      const hears = el('div', 'item');
      const line = el('div', 'words');
      line.append(el('b', '', `Listens with ${ears.hears_with_label}`), el('small', '', ears.basic ? 'This gets more words wrong than whisper.cpp. Install Opus Vela Voice, or name whisper.cpp in settings.json, and Chaser uses it.' : 'What you say is turned into words on this computer, and the recording is deleted straight after.'));
      const tried = el('p', 'result');
      tried.setAttribute('role', 'status');
      const test = button('control', 'Try it', async () => {
        test.disabled = true;
        tried.className = 'result';
        try { tried.textContent = await sample((note) => { tried.textContent = note; }); tried.className = 'result ok'; } catch (error) { tried.textContent = error.message; tried.className = 'result fail'; }
        test.disabled = false;
      });
      hears.append(line, test);
      body.append(hears, tried, el('h3', '', 'Chaser answering aloud'));
      const choice = el('div', 'field');
      choice.append(oneOf(Object.entries(ears.speaks_choices), ears.speaks, 'When Chaser speaks', (when) => hud.api('/v1/agent/voice/speak', { when }).then((value) => { ears = { ...ears, ...value }; setup(); }).catch((error) => { tried.textContent = error.message; })));
      body.append(choice);
      if (ears.own_voice) { body.append(el('p', 'hint small', `Speaks with ${ears.own_voice_name}.`)); return; }
      const found = voices();
      if (!found.length) { body.append(el('p', 'hint small', 'Windows has no voice installed on this computer.')); return; }
      const pick = el('select');
      pick.setAttribute('aria-label', 'Chaser\'s voice');
      for (const voice of found) { const option = el('option', '', voice.name.replace(/^Microsoft /, '')); option.value = voice.name; pick.append(option); }
      try { pick.value = localStorage.getItem(VOICE_KEY) || (found.find((voice) => voice.default) || found[0]).name; } catch (_) { /* The first is shown. */ }
      pick.addEventListener('change', () => { try { localStorage.setItem(VOICE_KEY, pick.value); } catch (_) { /* It lasts until this closes. */ } });
      const row = el('div', 'field');
      row.append(pick, button('control', 'Hear it', () => speak('Hello. This is how I\'ll sound.').catch((error) => { tried.textContent = error.message; })));
      body.append(row, el('p', 'hint small', 'These voices are part of Windows and stay on this computer.'));
    }

    // Four seconds of listening that only shows what was heard.
    async function sample(note) {
      let found;
      try { found = await open(false); } catch (error) { throw new Error(why(error)); }
      found.node.port.onmessage = (event) => { found.parts.push(event.data); found.size += event.data.length; };
      note('Say something now…');
      await new Promise((resolve) => { setTimeout(resolve, 4000); });
      shut(found);
      note('Working out what you said…');
      const heard = await hud.api('/v1/agent/voice/hear', { sound: base64(wav(found.parts, found.size, found.rate)) });
      return `Chaser heard: “${heard.text}”`;
    }

    window.chaserVoice = {
      talk, cancel, settings, finished, quiet, plain, mic: barMic,
      live, inTheWay, press,
      deaf(on) { deaf = on; },
      locked: () => locked,
      practise(act) { if (practice !== act) cancel(); practice = act; },
      busy: () => state !== 'off',
      // Pressing the words while they're shown puts them in the box to change.
      touch() { if (telling) { quiet(); return true; } if (state === 'shown') { edit(''); return true; } return false; },
      keys(text) { if (ears) { ears.keys = text; drawKeys(); } },
      wav: (parts, rate) => wav(parts, parts.reduce((sum, part) => sum + part.length, 0), rate),
      begin(controls) {
        hud = controls;
        $('toggle').append(drawn[0]);
        $('meta').after(drawn[1]);
        for (const box of drawn) box.setAttribute('aria-hidden', 'true');
        $('mic').addEventListener('click', press);
        $('bar-mic').addEventListener('pointerdown', barMic);
        $('bar-mic').addEventListener('click', (event) => { if (!event.detail) press(); });  // from the keyboard
        $('talk-cancel').addEventListener('click', cancel);
        $('talk-done').addEventListener('click', () => { if (state === 'shown') send(); else finish(); });
        // On the window, so while you're talking Esc and Enter come here first. The rest of the page uses them to close things and to send.
        window.addEventListener('keydown', (event) => {
          if (state === 'off') return;
          if (event.key === 'Escape') { event.stopImmediatePropagation(); cancel(); } else if (event.key === 'Enter' && state === 'shown') { event.preventDefault(); event.stopImmediatePropagation(); send(); }
        }, true);
        if ('speechSynthesis' in window) speechSynthesis.getVoices();  // the first call only starts them loading
        // An ordinary browser won't start any sound until you've pressed something. Chaser's own window may.
        hud.ears(false, true);
        if (window.chrome && window.chrome.webview) warm().catch(() => {}); else document.addEventListener('pointerdown', () => { warm().catch(() => {}); }, { once: true });
        hud.api('/v1/agent/voice').then((value) => { ears = { ...value, keys: (ears && ears.keys) || controls.keys() }; drawKeys(); $('mic').hidden = $('bar-mic').hidden = !value.hears_with || !navigator.mediaDevices; }).catch(() => {});
      },
    };
  })();
}
