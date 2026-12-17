/* ==========================================================================
   VinylSpin — static UI preview (sample data only; no audio, no backend).
   Open ui/index.html directly in a browser. Colors come from the active
   skin's CSS tokens in styles.css. The live input feed, detections,
   scrobbles and Discogs sync are simulated so the layout can be reviewed.
   There are no playback controls: VinylSpin listens to a record, it does
   not play audio.
   ========================================================================== */
(function () {
  'use strict';

  /* ---------- Sample data: [title, seconds] per side ---------- */
  var RECORDS = {
    dsotm: {
      id: 'dsotm', artist: 'Pink Floyd', title: 'The Dark Side of the Moon', year: 1973,
      format: 'LP', rpm: '33\u2153', catno: 'SHVL 804', art: 'prism',
      sides: {
        A: [['Speak to Me / Breathe', 237], ['On the Run', 215], ['Time', 413], ['The Great Gig in the Sky', 283]],
        B: [['Money', 383], ['Us and Them', 469], ['Any Colour You Like', 206], ['Brain Damage', 226], ['Eclipse', 123]]
      }
    },
    wall: {
      id: 'wall', artist: 'Pink Floyd', title: 'The Wall', year: 1979,
      format: '2\u00D7LP', rpm: '33\u2153', catno: 'SHDW 411', art: 'bricks',
      sides: {
        A: [['In the Flesh?', 200], ['The Thin Ice', 147], ['Another Brick in the Wall, Pt. 1', 191], ['The Happiest Days of Our Lives', 106], ['Another Brick in the Wall, Pt. 2', 239], ['Mother', 332]],
        B: [['Goodbye Blue Sky', 165], ['Empty Spaces', 130], ['Young Lust', 205], ['One of My Turns', 221], ["Don't Leave Me Now", 248], ['Another Brick in the Wall, Pt. 3', 74], ['Goodbye Cruel World', 76]],
        C: [['Hey You', 280], ['Is There Anybody Out There?', 164], ['Nobody Home', 206], ['Vera', 95], ['Bring the Boys Back Home', 81], ['Comfortably Numb', 383]],
        D: [['The Show Must Go On', 96], ['In the Flesh', 255], ['Run Like Hell', 260], ['Waiting for the Worms', 244], ['Stop', 30], ['The Trial', 313], ['Outside the Wall', 101]]
      }
    }
  };

  var SIDE_LETTERS = ['A', 'B', 'C', 'D'];

  // Records heard but not found in the Discogs collection (sample).
  var MISSING = [
    { artist: 'Radiohead', title: 'OK Computer', reason: 'Not in Discogs collection' },
    { artist: 'Talking Heads', title: 'Remain in Light', reason: 'Pressing not matched' },
    { artist: 'Nina Simone', title: 'Pastel Blues', reason: 'Tracklist incomplete' },
    { artist: 'Joni Mitchell', title: 'Blue', reason: 'Not in Discogs collection' }
  ];

  // Audio inputs (values match the <option> values in index.html). Gain only
  // scales the simulated signal meter.
  var INPUT_GAIN = { 'line-uca202': 1, 'line-onboard': 0.9, 'mic-array': 0.5, 'mic-usb': 0.55 };

  // What "Sample Now" pretends to hear, in order, then wraps around.
  var DETECTS = [
    { rec: 'wall', title: 'Comfortably Numb', pos: 95, match: 97 },
    { rec: 'dsotm', title: 'Money', pos: 40, match: 99 },
    { rec: 'dsotm', title: 'Time', pos: 204, match: 99 }
  ];

  var SKINS = { 'midnight-cobalt': 'Midnight Cobalt', 'classic-slate': 'Classic Slate', 'dark-olive': 'Dark Olive' };

  /* ---------- Helpers ---------- */
  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text != null) { n.textContent = text; }
    return n;
  }
  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function fmt(s) { s = Math.max(0, Math.floor(s)); return Math.floor(s / 60) + ':' + pad2(s % 60); }
  function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }
  function groupInt(n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }

  // Flat, continuously numbered tracklist across all sides (01, 02, ... as on Discogs).
  function flatten(rec) {
    if (rec.flat) { return rec.flat; }
    var out = [];
    SIDE_LETTERS.forEach(function (side) {
      (rec.sides[side] || []).forEach(function (t) {
        out.push({ i: out.length, side: side, n: out.length + 1, title: t[0], dur: t[1] });
      });
    });
    rec.flat = out;
    return out;
  }
  function sideTracks(rec, side) {
    return flatten(rec).filter(function (t) { return t.side === side; });
  }
  function hasSide(rec, side) { return !!(rec.sides[side] && rec.sides[side].length); }

  /* ---------- State ---------- */
  var state = {
    rec: RECORDS.dsotm,
    cur: 2,               // "Time"
    side: 'A',            // side tab being viewed
    pos: 204,             // seconds heard of the current track (03:24)
    listening: true,
    sel: null,            // selected row (flat index) in the tracklist
    scrobbled: {},        // "recordId:index" -> true
    submitted: false,     // current track already sent to Last.fm
    total: 14852,         // Last.fm scrobble count (sample)
    detectIdx: 0,
    match: 99,
    syncing: false,
    peek: false,          // user is looking at a side other than the one spinning
    ended: false          // last track of the record finished
  };
  state.scrobbled['dsotm:0'] = true;
  state.scrobbled['dsotm:1'] = true;
  state.side = flatten(state.rec)[state.cur].side;

  function track() { return flatten(state.rec)[state.cur]; }
  function skey(i) { return state.rec.id + ':' + i; }

  /* ---------- Status log ---------- */
  function stamp() {
    var d = new Date();
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  // level: ok | warn | bad | info
  function logLine(level, msg, when) {
    var t = when || stamp();
    var cls = level === 'info' ? '' : level;
    var bar = $('statusMsg');
    bar.textContent = '[' + t + '] ' + msg;
    var row = el('div', 'logline');
    row.appendChild(el('time', null, t));
    row.appendChild(el('span', cls, msg));
    var panel = $('logPanel');
    panel.appendChild(row);
    while (panel.children.length > 200) { panel.removeChild(panel.firstChild); }
    panel.scrollTop = panel.scrollHeight;
  }

  function setLogOpen(open) {
    $('logPanel').hidden = !open;
    $('logToggle').setAttribute('aria-expanded', String(open));
    $('logToggle').innerHTML = open ? 'Collapse Log &#9650;' : 'Expand Log &#9660;';
    if (open) { $('logPanel').scrollTop = $('logPanel').scrollHeight; }
    resizeCanvases();
  }

  /* ---------- Tracklist (Side tabs + table) ---------- */
  function pct() {
    var d = track().dur;
    return d ? Math.min(100, Math.round(state.pos / d * 100)) : 0;
  }
  function nowStatusText() { return 'Now Spinning \u25C0 (' + pct() + '% heard)'; }

  function statusFor(t) {
    if (t.i === state.cur) { return { cls: 'st-now', text: nowStatusText() }; }
    if (state.scrobbled[skey(t.i)]) { return { cls: 'st-scrobbled', text: 'Scrobbled \u2713' }; }
    return { cls: 'st-upcoming', text: t.i < state.cur ? 'Not heard' : 'Upcoming' };
  }

  function selectRow(i) {
    state.sel = i;
    if (state.peek) { armPeek(); }   // still browsing: keep the peek alive
    var rows = $('tracks').children;
    for (var k = 0; k < rows.length; k++) {
      var on = Number(rows[k].dataset.i) === i;
      rows[k].classList.toggle('is-selected', on);
      rows[k].setAttribute('aria-selected', String(on));
    }
  }

  function renderPreview() {
    var box = $('sidePreview');
    var next = SIDE_LETTERS[SIDE_LETTERS.indexOf(state.side) + 1];
    if (!next || !hasSide(state.rec, next)) { box.hidden = true; return; }
    var bits = sideTracks(state.rec, next).slice(0, 3).map(function (t) {
      return pad2(t.n) + '. ' + t.title + ' (' + fmt(t.dur) + ')';
    });
    box.textContent = 'Side ' + next + ' Preview: ' + bits.join(' | ');
    box.hidden = false;
  }

  function renderTracks() {
    var body = $('tracks');
    body.textContent = '';
    sideTracks(state.rec, state.side).forEach(function (t) {
      var st = statusFor(t);
      var row = el('tr', 'trow' + (t.i === state.cur ? ' is-current' : '') + (t.i === state.sel ? ' is-selected' : ''));
      row.tabIndex = 0;
      row.dataset.i = String(t.i);
      row.appendChild(el('td', 'col-num tnum', pad2(t.n) + '.'));
      var cell = el('td');
      var wrap = el('div', 'title-wrap');
      wrap.appendChild(el('span', 't', t.title));
      wrap.appendChild(el('span', 'leader'));
      cell.appendChild(wrap);
      row.appendChild(cell);
      row.appendChild(el('td', 'col-dur tnum', fmt(t.dur)));
      row.appendChild(el('td', 'col-status ' + st.cls, st.text));
      row.addEventListener('click', function () { selectRow(t.i); });
      row.addEventListener('dblclick', function () { manualMatch(t.i); });
      row.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); manualMatch(t.i); }
        else if (e.key === ' ') { e.preventDefault(); selectRow(t.i); }
      });
      body.appendChild(row);
    });

    SIDE_LETTERS.forEach(function (s) {
      var tab = $('tab' + s);
      var on = s === state.side;
      tab.disabled = !hasSide(state.rec, s);
      tab.setAttribute('aria-selected', String(on));
      tab.tabIndex = on ? 0 : -1;
    });
    renderPreview();
    updateSideUI();
  }

  /* ---------- Automatic side following ----------
     state.side   = side shown in the table (viewed)
     activeSide() = side of the track that is spinning now (detected)
     The view follows the active side on every detection / track change.
     Picking another tab is only a temporary peek: it returns on its own
     after PEEK_MS, on "Back to Side X", or at the next detection. */
  var PEEK_MS = 20000;
  var peekTimer = null;

  function activeSide() { return track().side; }

  function clearPeek() {
    if (peekTimer) { clearTimeout(peekTimer); peekTimer = null; }
    state.peek = false;
  }

  function armPeek() {
    if (peekTimer) { clearTimeout(peekTimer); peekTimer = null; }
    if (state.peek) { peekTimer = setTimeout(followNow, PEEK_MS); }
  }

  function followNow() {
    clearPeek();
    if (state.side !== activeSide()) {
      state.side = activeSide();
      state.sel = null;
      renderTracks();
    } else {
      updateSideUI();
    }
  }

  function flashSide() {
    ['sideBadge', 'sideChip'].forEach(function (id) {
      var n = $(id);
      n.classList.remove('is-flash');
      void n.offsetWidth;           // restart the CSS animation
      n.classList.add('is-flash');
    });
  }

  function updateSideUI() {
    var now = activeSide();
    $('sideBadge').textContent = 'Side ' + now;
    var chip = $('sideChip');
    chip.textContent = state.peek
      ? 'Viewing Side ' + state.side + ' \u00B7 now on Side ' + now
      : 'Now on Side ' + now + ' \u00B7 auto-follow';
    chip.classList.toggle('is-peek', state.peek);
    var back = $('btnFollow');
    back.hidden = !state.peek;
    back.textContent = 'Back to Side ' + now;
    SIDE_LETTERS.forEach(function (s) {
      var tab = $('tab' + s);
      var isNow = s === now;
      tab.classList.toggle('is-now', isNow);
      if (isNow) { tab.title = 'Now spinning'; } else { tab.removeAttribute('title'); }
    });
  }

  // Manual tab pick = temporary peek, never the primary workflow.
  function setSide(side) {
    if (side === state.side || !hasSide(state.rec, side)) { return; }
    state.side = side;
    state.sel = null;
    state.peek = side !== activeSide();
    armPeek();
    renderTracks();
  }

  /* ---------- Now Spinning card, art column, service pills ---------- */
  function setPill(id, label, on) {
    var p = $(id);
    p.textContent = label + (on ? ' \u2713' : '');
    p.classList.toggle('is-off', !on);
  }

  function updateNow() {
    var rec = state.rec;
    var t = track();
    $('nowHead').textContent = 'Now Spinning: ' + rec.artist + ' \u2014 ' + t.title;
    $('nowTitle').textContent = t.title;
    $('nowAlbum').textContent = rec.artist + ' \u2014 ' + rec.title + ' (' + rec.year + ' ' + rec.format.replace('2\u00D7', '') + ')';
    $('nowSub').textContent = 'Side ' + t.side + ', Track ' + t.n + ' \u00B7 ' + fmt(state.pos).replace(/^(\d):/, '0$1:') + ' / ' + fmt(t.dur).replace(/^(\d):/, '0$1:');

    var on = state.listening;
    setPill('pillLastfm', on ? (state.submitted ? 'Last.fm: Scrobbled' : 'Last.fm: Scrobbling') : 'Last.fm: Idle', on);
    setPill('pillLb', on ? 'ListenBrainz: Scrobbling' : 'ListenBrainz: Idle', on);
    setPill('pillDiscord', on ? 'Discord RPC: Active' : 'Discord RPC: Idle', on);

    var link = $('discogsLink');
    link.href = 'https://www.discogs.com/search/?q=' + encodeURIComponent(rec.artist + ' ' + rec.title) + '&type=release';
    $('discogsText').textContent = 'View release on Discogs (ID: #' + rec.catno + ')';
    $('metaFormat').textContent = rec.format + ' ' + rec.rpm + ' RPM';
    $('metaMatch').textContent = 'Match confidence: ' + state.match + '%';
    document.title = (on ? '\u25CF ' : '') + t.title + ' \u2014 VinylSpin';
  }

  // Cheap per-second refresh: only the text that depends on the heard-time clock.
  function updateClock() {
    var t = track();
    $('nowSub').textContent = 'Side ' + t.side + ', Track ' + t.n + ' \u00B7 ' + fmt(state.pos).replace(/^(\d):/, '0$1:') + ' / ' + fmt(t.dur).replace(/^(\d):/, '0$1:');
    var cur = $('tracks').querySelector('tr.is-current .col-status');
    if (cur) { cur.textContent = nowStatusText(); }
    // Last.fm rule: scrobble once half the track (or 4 minutes) has been heard.
    if (state.listening && !state.submitted && state.pos >= Math.min(t.dur / 2, 240)) {
      scrobbleCurrent('50% heard');
    }
  }

  function setListening(on) {
    state.listening = on;
    $('btnStart').disabled = on;
    $('btnStopListen').disabled = !on;
    var pill = $('listenPill');
    pill.classList.toggle('is-idle', !on);
    $('listenText').textContent = on ? 'Listening' : 'Idle';
    $('sigState').textContent = on ? 'Active' : 'Idle';
    $('sigState').className = on ? 'ok' : 'warn';
    updateNow();
  }

  // Confirms the track on screen: scrobbles it once, as VinylSpin does after a confirmed match.
  function scrobbleCurrent(how) {
    var k = skey(state.cur);
    if (state.scrobbled[k] || state.submitted) { return; }
    state.scrobbled[k] = true;
    state.submitted = true;
    state.total += 1;
    logLine('ok', 'Scrobble submitted to Last.fm (Total: ' + groupInt(state.total) + ')' + (how ? ' \u2014 ' + how : ''));
    updateNow();
  }

  /* ---------- Detection (simulated recognition) ---------- */
  function findTrack(rec, title) {
    var all = flatten(rec);
    for (var i = 0; i < all.length; i++) { if (all[i].title === title) { return all[i].i; } }
    return 0;
  }

  // Show a recognized track. `seconds` is how far into the track the sample landed.
  function showDetection(rec, index, seconds, match) {
    var changedRecord = rec !== state.rec;
    var prevSide = activeSide();
    var prevView = state.side;
    state.rec = rec;
    state.cur = index;
    state.pos = seconds;
    state.match = match;
    state.submitted = !!state.scrobbled[skey(index)];
    state.sel = null;
    state.ended = false;
    clearPeek();                    // a new detection always returns the view to the spinning side
    state.side = track().side;
    if (changedRecord) { drawArt(); }
    renderTracks();
    updateNow();
    var sideChanged = !changedRecord && prevSide !== state.side;
    if (sideChanged) {
      logLine('info', 'Side ' + state.side + ' is now spinning \u2014 tracklist switched automatically');
    }
    if (sideChanged || changedRecord || prevView !== state.side) { flashSide(); }
  }

  // The heard-clock reached the end of the track: the next track starts,
  // and the side tab follows it automatically (e.g. A4 -> B1).
  function advanceTrack() {
    var next = flatten(state.rec)[state.cur + 1];
    if (!next) {
      state.ended = true;
      logLine('info', 'End of record: ' + state.rec.title + ' (waiting for the next detection)');
      return;
    }
    logLine('ok', 'Track change: ' + state.rec.artist + ' \u2014 ' + next.title + ' (Side ' + next.side + ', ' + pad2(next.n) + ')');
    showDetection(state.rec, next.i, 0, state.match);
  }

  function sampleNow() {
    if (!state.listening) {
      logLine('warn', 'Start listening first, then Sample Now');
      return;
    }
    var d = DETECTS[state.detectIdx % DETECTS.length];
    state.detectIdx += 1;
    var rec = RECORDS[d.rec];
    var idx = findTrack(rec, d.title);
    logLine('info', 'Sampling ' + $('inputSelect').selectedOptions[0].textContent.replace(/^\[\d+\]\s*/, '') + ' ...');
    var btn = $('btnSample');
    btn.disabled = true;
    setTimeout(function () {
      btn.disabled = false;
      logLine('ok', 'Match: ' + rec.artist + ' \u2014 ' + d.title + ' (' + d.match + '%, Side ' + flatten(rec)[idx].side + ')');
      showDetection(rec, idx, d.pos, d.match);
      if (!state.scrobbled[skey(idx)]) {
        setTimeout(function () {
          // Only scrobble if the same track is still on screen.
          if (state.rec === rec && state.cur === idx) { scrobbleCurrent('sample match'); }
        }, 900);
      }
    }, 900);
  }

  // Double-click / Enter on a tracklist row: tell VinylSpin what is spinning.
  function manualMatch(i) {
    var t = flatten(state.rec)[i];
    showDetection(state.rec, i, 0, 100);
    logLine('ok', 'Manual match: ' + state.rec.artist + ' \u2014 ' + t.title + ' (' + t.side + ', ' + pad2(t.n) + ')');
    scrobbleCurrent('manual');
  }

  function startListening() {
    if (state.listening) { return; }
    setListening(true);
    logLine('ok', 'Listening on ' + $('inputSelect').selectedOptions[0].textContent);
  }
  function stopListening() {
    if (!state.listening) { return; }
    setListening(false);
    logLine('warn', 'Stopped listening');
  }

  function syncDiscogs() {
    if (state.syncing) { return; }
    state.syncing = true;
    var btn = $('btnSync');
    btn.disabled = true;
    btn.textContent = 'Syncing\u2026';
    logLine('info', '[Discogs] Syncing collection ...');
    setTimeout(function () {
      state.syncing = false;
      btn.disabled = false;
      btn.textContent = 'Sync Discogs';
      logLine('ok', '[Discogs] Collection synced: 144 releases');
    }, 1800);
  }

  function hash(str) {
    var h = 2166136261;
    for (var i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
    return h >>> 0;
  }

  /* ---------- Canvas: skin colors, album art, waveform ---------- */
  var colors = {};
  function readColors() {
    var cs = getComputedStyle(document.documentElement);
    ['--wave-played', '--wave-live', '--wave-cursor', '--bg-inset', '--border'].forEach(function (k) {
      colors[k] = cs.getPropertyValue(k).trim();
    });
  }

  function sizeCanvas(c) {
    var dpr = window.devicePixelRatio || 1;
    var w = Math.max(1, Math.round(c.clientWidth * dpr));
    var h = Math.max(1, Math.round(c.clientHeight * dpr));
    if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
    return dpr;
  }
  function resizeCanvases() { sizeCanvas($('wave')); }

  // Procedural placeholder artwork (sample only). The prism record gets a
  // Dark Side-style triangle and spectrum; others get a hash-derived vinyl look.
  function drawArt() {
    var c = $('art');
    var g = c.getContext('2d');
    var W = c.width, H = c.height;
    var rec = state.rec;
    var h = hash(rec.id) % 360;
    g.clearRect(0, 0, W, H);
    g.fillStyle = rec.art === 'prism' ? '#0a0a0a' : rec.art === 'bricks' ? '#e9e4d6' : 'hsl(' + h + ',45%,22%)';
    g.fillRect(0, 0, W, H);
    if (rec.art === 'bricks') {
      var bh = H / 9, bw = W / 4;
      g.strokeStyle = '#2b2b2b';
      g.lineWidth = Math.max(1, W / 120);
      for (var row = 0; row < 9; row++) {
        var off = row % 2 ? bw / 2 : 0;
        g.beginPath();
        g.moveTo(0, row * bh); g.lineTo(W, row * bh);
        for (var x = -off; x < W; x += bw) { g.moveTo(x, row * bh); g.lineTo(x, (row + 1) * bh); }
        g.stroke();
      }
    } else if (rec.art === 'prism') {
      var cx = W / 2, cy = H / 2, s = W * 0.34;
      var spectrum = ['#e8312a', '#f58a1f', '#f7e11d', '#35b34a', '#2b7de0', '#7a3fb5'];
      spectrum.forEach(function (col, i) {
        var y = cy - s * 0.1 + (i - 2.5) * (s * 0.13);
        g.fillStyle = col;
        g.fillRect(cx + s * 0.05, y, W - cx - s * 0.05, s * 0.11);
      });
      g.fillStyle = '#f2f2f2';
      g.fillRect(0, cy - s * 0.08, cx - s * 0.1, s * 0.05);
      g.beginPath();
      g.moveTo(cx, cy - s);
      g.lineTo(cx + s * 0.9, cy + s * 0.65);
      g.lineTo(cx - s * 0.9, cy + s * 0.65);
      g.closePath();
      g.fillStyle = 'rgba(255,255,255,0.12)';
      g.fill();
      g.lineWidth = Math.max(1, W / 48);
      g.strokeStyle = '#f2f2f2';
      g.stroke();
    } else {
      var r = W * 0.42;
      g.fillStyle = '#0b0b0b';
      g.beginPath(); g.arc(W / 2, H / 2, r, 0, Math.PI * 2); g.fill();
      g.strokeStyle = 'rgba(255,255,255,0.08)';
      g.lineWidth = 1;
      for (var k = 0.45; k < 0.95; k += 0.08) {
        g.beginPath(); g.arc(W / 2, H / 2, r * k, 0, Math.PI * 2); g.stroke();
      }
      g.fillStyle = 'hsl(' + h + ',70%,55%)';
      g.beginPath(); g.arc(W / 2, H / 2, r * 0.36, 0, Math.PI * 2); g.fill();
      g.fillStyle = '#0b0b0b';
      g.beginPath(); g.arc(W / 2, H / 2, r * 0.05, 0, Math.PI * 2); g.fill();
    }
  }

  /* ---------- Live input feed (simulated; two lanes = left / right channel) ---------- */
  var BARS = 150;
  var feed = { l: [], r: [], cursor: 0, env: 0.5, lastWrite: 0, dbTick: -1 };
  (function seedFeed() {
    for (var i = 0; i < BARS; i++) {
      feed.l.push(0.15 + Math.random() * 0.5);
      feed.r.push(0.15 + Math.random() * 0.5);
    }
    feed.cursor = Math.floor(BARS * 0.47);
  })();

  // One new sample per ~45 ms while listening. Amplitude drifts like music,
  // scaled by the selected input's gain; silence when not listening.
  function pushFeed(now) {
    if (now - feed.lastWrite < 45) { return; }
    feed.lastWrite = now;
    var gain = INPUT_GAIN[$('inputSelect').value] || 1;
    var a = 0.03, b = 0.03;
    if (state.listening) {
      feed.env = clamp(feed.env + (Math.random() - 0.5) * 0.28, 0.2, 1);
      a = clamp(feed.env * gain * (0.5 + Math.random() * 0.5), 0.04, 1);
      b = clamp(feed.env * gain * (0.45 + Math.random() * 0.5), 0.04, 1);
    }
    feed.l[feed.cursor] = a;
    feed.r[feed.cursor] = b;
    feed.cursor = (feed.cursor + 1) % BARS;
  }

  // Bars stay inside their own lane (never taller than the lane, never past the
  // canvas edges), so the meter cannot clip at any window size or zoom level.
  function drawLane(g, data, top, laneH, W, dpr) {
    var barW = W / BARS;
    var gap = barW >= 3 * dpr ? Math.max(1, Math.round(dpr)) : 0;
    var mid = top + laneH / 2;
    var maxH = Math.max(dpr, laneH);
    for (var i = 0; i < BARS; i++) {
      // Left of the sweep cursor = freshly captured (green); right of it = previous pass (amber).
      g.fillStyle = i < feed.cursor ? colors['--wave-played'] : colors['--wave-live'];
      var bh = clamp(data[i] * laneH * 0.9, dpr, maxH);
      var x = Math.floor(i * barW);
      var w = Math.max(1, Math.floor((i + 1) * barW) - x - gap);
      g.fillRect(x, Math.round(mid - bh / 2), Math.min(w, W - x), Math.round(bh));
    }
  }

  function drawWave(now) {
    var c = $('wave');
    if (!c.clientWidth || !c.clientHeight) { return; }   // hidden or collapsed: nothing to draw
    var dpr = sizeCanvas(c);
    var g = c.getContext('2d');
    var W = c.width, H = c.height;
    pushFeed(now);
    g.clearRect(0, 0, W, H);
    var pad = Math.max(2, Math.round(5 * dpr));
    var laneH = Math.max(dpr * 4, (H - pad * 3) / 2);
    g.globalAlpha = state.listening ? 1 : 0.35;           // dim, still-clean meter when idle
    drawLane(g, feed.l, pad, laneH, W, dpr);
    drawLane(g, feed.r, pad * 2 + laneH, laneH, W, dpr);
    g.globalAlpha = 1;
    var px = Math.round(feed.cursor / BARS * W);
    g.fillStyle = colors['--wave-cursor'];
    g.fillRect(clamp(px, 0, W - Math.max(1, Math.round(dpr))), 0, Math.max(1, Math.round(dpr)), H);
    if (Math.floor(now / 250) !== feed.dbTick) {
      feed.dbTick = Math.floor(now / 250);
      var db = state.listening ? Math.round(-27 + feed.env * 7 * (INPUT_GAIN[$('inputSelect').value] || 1)) : -90;
      $('dbReadout').textContent = state.listening ? db + ' dB' : '-\u221E dB';
    }
  }

  /* ---------- Skins ---------- */
  function setSkin(name, silent) {
    if (!SKINS[name]) { name = 'midnight-cobalt'; }
    document.documentElement.setAttribute('data-skin', name);
    $('skinSelect').value = name;
    try { localStorage.setItem('vinylspin.skin', name); } catch (e) { /* file:// may block storage */ }
    readColors();   // skins recolor the UI only; album art is never redrawn or tinted here
    if (!silent) { logLine('ok', 'Skin changed to ' + SKINS[name]); }
  }

  /* ---------- Missing Records modal ---------- */
  var missing = MISSING.slice();
  var missingSel = null;

  function renderMissing() {
    var box = $('missingList');
    box.textContent = '';
    var badge = $('missingBadge');
    badge.textContent = String(missing.length);
    badge.classList.toggle('is-zero', missing.length === 0);
    $('missingSearch').disabled = missingSel === null;
    $('missingDismiss').disabled = missingSel === null;
    if (!missing.length) {
      box.appendChild(el('div', 'empty-state', 'No missing records'));
      return;
    }
    missing.forEach(function (m, i) {
      var row = el('div', 'mrow');
      row.setAttribute('role', 'option');
      row.tabIndex = 0;
      if (i === missingSel) { row.classList.add('is-selected'); row.setAttribute('aria-selected', 'true'); }
      row.appendChild(el('span', 'name', m.artist + ' \u2014 ' + m.title));
      row.appendChild(el('span', 'reason', m.reason));
      row.addEventListener('click', function () { missingSel = i; renderMissing(); });
      row.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); missingSel = i; renderMissing(); }
      });
      box.appendChild(row);
    });
  }

  function openMissing() {
    missingSel = null;
    renderMissing();
    var dlg = $('missingDlg');
    if (typeof dlg.showModal === 'function') { dlg.showModal(); } else { dlg.setAttribute('open', ''); }
    logLine('warn', missing.length + ' record(s) missing from the Discogs collection');
  }
  function closeMissing() {
    var dlg = $('missingDlg');
    if (typeof dlg.close === 'function') { dlg.close(); } else { dlg.removeAttribute('open'); }
    $('missingBtn').focus();
  }

  /* ---------- Settings modal (preview only: nothing is stored or sent) ---------- */
  function openSettings() {
    var dlg = $('settingsDlg');
    if (typeof dlg.showModal === 'function') { dlg.showModal(); } else { dlg.setAttribute('open', ''); }
    $('setLfmUser').focus();
  }
  function closeSettings() {
    var dlg = $('settingsDlg');
    if (typeof dlg.close === 'function') { dlg.close(); } else { dlg.removeAttribute('open'); }
    $('btnSettings').focus();
  }

  /* ---------- Animation loop ---------- */
  // The "heard" clock only tells how far into the current track the listener is
  // (it advances while listening; it is not audio playback).
  var last = performance.now();
  var lastSecond = -1;
  function frame(now) {
    var dt = Math.min(0.25, (now - last) / 1000);
    last = now;
    if (state.listening && !state.ended) {
      state.pos = Math.min(track().dur, state.pos + dt);
      var s = Math.floor(state.pos);
      if (s !== lastSecond) { lastSecond = s; updateClock(); }
      if (state.pos >= track().dur) { advanceTrack(); }
    }
    drawWave(now);
    requestAnimationFrame(frame);
  }

  /* ---------- Init ---------- */
  function init() {
    var saved = null;
    try { saved = localStorage.getItem('vinylspin.skin'); } catch (e) { saved = null; }
    setSkin(saved || 'midnight-cobalt', true);

    renderTracks();
    renderMissing();
    setListening(true);

    // Seed the (collapsed) status log with plausible lines.
    logLine('ok', 'VinylSpin UI preview started (sample data)', '01:05:12');
    logLine('ok', '[Discogs] 144 releases cached', '01:05:13');
    logLine('warn', MISSING.length + ' record(s) missing from the Discogs collection', '01:05:13');
    logLine('ok', 'Listening on [2] Line In (Behringer UCA202) (MME, 2ch)', '01:05:20');
    logLine('ok', 'Match: Pink Floyd \u2014 Time (99%, Side A)', '01:06:48');
    logLine('ok', 'Scrobble submitted to Last.fm (Total: ' + groupInt(state.total) + ')', '01:07:30');

    // Listening controls
    $('btnStart').addEventListener('click', startListening);
    $('btnStopListen').addEventListener('click', stopListening);
    $('btnSample').addEventListener('click', sampleNow);
    $('btnSync').addEventListener('click', syncDiscogs);
    $('btnRefresh').addEventListener('click', function () {
      logLine('ok', 'Audio devices refreshed: ' + $('inputSelect').options.length + ' inputs found');
    });
    $('inputSelect').addEventListener('change', function (e) {
      logLine('ok', 'Audio input: ' + e.target.selectedOptions[0].textContent);
    });

    // Side tabs (A / B / C / D); arrow keys move between sides that exist.
    SIDE_LETTERS.forEach(function (s) {
      $('tab' + s).addEventListener('click', function () { setSide(s); });
    });
    document.querySelector('.tabs').addEventListener('keydown', function (e) {
      var d = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
      if (!d) { return; }
      var i = SIDE_LETTERS.indexOf(state.side) + d;
      while (i >= 0 && i < SIDE_LETTERS.length && !hasSide(state.rec, SIDE_LETTERS[i])) { i += d; }
      if (i >= 0 && i < SIDE_LETTERS.length) {
        setSide(SIDE_LETTERS[i]);
        $('tab' + SIDE_LETTERS[i]).focus();
      }
    });

    // Link buttons under the tracklist (mock actions)
    $('lnkInfo').addEventListener('click', function () {
      logLine('ok', 'Opening release info: ' + state.rec.artist + ' \u2014 ' + state.rec.title + ' (' + state.rec.catno + ')');
    });
    $('lnkMatch').addEventListener('click', function () {
      logLine('info', 'Manual match: double-click a track in the list to confirm it');
    });
    $('lnkLastfm').addEventListener('click', function () {
      logLine('ok', 'Opening Last.fm profile (mock)');
    });
    $('discogsLink').addEventListener('click', function () {
      logLine('ok', 'Opening Discogs release page for ' + state.rec.title);
    });

    // Skin dropdown + log strip
    $('btnFollow').addEventListener('click', followNow);
    $('skinSelect').addEventListener('change', function (e) { setSkin(e.target.value); });
    $('logToggle').addEventListener('click', function () { setLogOpen($('logPanel').hidden); });

    // Missing Records modal
    $('missingBtn').addEventListener('click', openMissing);
    $('missingClose').addEventListener('click', closeMissing);
    $('missingDone').addEventListener('click', closeMissing);
    $('missingSearch').addEventListener('click', function () {
      var m = missing[missingSel];
      if (m) { logLine('ok', 'Searching Discogs for ' + m.artist + ' \u2014 ' + m.title + ' (mock)'); }
    });
    $('missingDismiss').addEventListener('click', function () {
      if (missingSel === null) { return; }
      var m = missing.splice(missingSel, 1)[0];
      missingSel = null;
      renderMissing();
      logLine('warn', 'Dismissed: ' + m.artist + ' \u2014 ' + m.title);
    });
    $('missingDlg').addEventListener('click', function (e) {
      if (e.target === e.currentTarget) { closeMissing(); } // backdrop click
    });

    // Settings modal + Buy Me a Coffee
    $('btnSettings').addEventListener('click', openSettings);
    $('settingsClose').addEventListener('click', closeSettings);
    $('settingsCancel').addEventListener('click', closeSettings);
    // Link buttons mirror the Tk Settings window. A browser cannot open folders or run the Last.fm auth flow.
    $('btnGetLfmSession').addEventListener('click', function () {
      logLine('info', 'Preview: the desktop app opens Last.fm to authorize, then fetches the session key');
    });
    $('btnGetLbToken').addEventListener('click', function () {
      logLine('ok', 'Opening ListenBrainz settings page');
    });
    $('btnGetDiscogsToken').addEventListener('click', function () {
      logLine('ok', 'Opening Discogs developer settings page');
    });
    $('btnOpenDataFolder').addEventListener('click', function () {
      logLine('info', 'Preview: the desktop app opens %APPDATA%\\VinylSpin in Explorer');
    });
    $('settingsForm').addEventListener('submit', function (e) {
      e.preventDefault();
      logLine('ok', 'Settings saved (preview only, nothing stored)');
      closeSettings();
    });
    $('settingsDlg').addEventListener('click', function (e) {
      if (e.target === e.currentTarget) { closeSettings(); } // backdrop click
    });
    $('btnCoffee').addEventListener('click', function () {
      logLine('ok', 'Opening Buy Me a Coffee page');
    });

    window.addEventListener('resize', resizeCanvases);
    if (typeof ResizeObserver === 'function') {
      // Keeps the meter sharp when the card changes size without a window resize
      // (log panel toggle, layout wrap, browser zoom).
      new ResizeObserver(resizeCanvases).observe($('wave'));
    }
    drawArt();
    resizeCanvases();
    requestAnimationFrame(frame);
  }

  init();
})();
