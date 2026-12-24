/* ==========================================================================
   VinylSpin UI. In the desktop app (pywebview) every action goes through
   window.pywebview.api.* and every update arrives via VinylBridge.onEvent().
   Opened in a plain browser there is no backend, so a tiny mock (see the
   bottom of this file) stands in so the layout can still be reviewed.
   There are no playback controls: VinylSpin listens to a record, it does
   not play audio, and the Discogs cache has no track durations, so the
   Now Spinning clock shows elapsed time since the last detection.
   ========================================================================== */
(function () {
  'use strict';

  var SKINS = { 'midnight-cobalt': 'Midnight Cobalt', 'classic-slate': 'Classic Slate', 'dark-olive': 'Dark Olive' };
  var PEEK_MS = 20000;
  var BARS = 150;
  var FLAT_DB = -120;
  var MIN_DB = -60;   // meter floor: anything quieter draws as a minimal bar
  var PLACEHOLDER_ART = 'data:image/svg+xml;utf8,' + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="#0b0b0b"/>' +
    '<circle cx="50" cy="50" r="42" fill="#151515" stroke="#2a2a2a"/><circle cx="50" cy="50" r="30" fill="none" stroke="#222"/>' +
    '<circle cx="50" cy="50" r="14" fill="#3a4a6b"/><circle cx="50" cy="50" r="2.5" fill="#0b0b0b"/></svg>');

  /* ---------- Helpers ---------- */
  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text != null) { n.textContent = text; }
    return n;
  }
  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function fmt(s) { s = Math.max(0, Math.floor(s)); return pad2(Math.floor(s / 60)) + ':' + pad2(s % 60); }
  function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }

  /* ---------- State ---------- */
  var state = {
    status: 'idle',        // idle | listening | stopping
    tl: null,              // {release_id, artist, title, year, sides[], tracks[{i, side, pos, title}]}
    now: null,             // last confirmed detection payload
    cur: -1,               // index into tl.tracks of the spinning track (-1 = unknown)
    side: '',              // side tab being viewed
    peek: false,           // viewing a side other than the one spinning
    sel: null,
    scrobbled: {},         // "releaseId:index" -> true
    level: FLAT_DB,
    media: [],             // [{key, label}] formats the backend knows
    medium: '',            // key of the format being played
    syncing: false,
    coffeeUrl: '',
    unmatched: null,       // heard but not confirmed, shown while nothing else is playing
    looking: false,        // a tracklist is being looked up on Discogs
    off: null,             // unanswered record that is not in Discogs: {id, artist, track, album, art_url, held, more}
    missing: [],
    missingSel: {}         // key -> true
  };
  var bridge = null;       // real pywebview api, or the mock
  var peekTimer = null;

  function listening() { return state.status === 'listening'; }
  function tracks() { return state.tl ? state.tl.tracks : []; }
  function sides() { return state.tl ? state.tl.sides : []; }
  function skey(i) { return (state.tl ? state.tl.release_id : '') + ':' + i; }
  function sideLetter(label) { return String(label || '').replace(/^Side\s+/i, ''); }

  /* ---------- Bridge calls ---------- */
  // Every call resolves to a plain value; a failure is logged and resolves to {ok:false}.
  function call(name) {
    var args = Array.prototype.slice.call(arguments, 1);
    if (!bridge || typeof bridge[name] !== 'function') { return Promise.resolve({ ok: false, error: 'Backend not ready' }); }
    return Promise.resolve().then(function () { return bridge[name].apply(bridge, args); }).catch(function (e) {
      logLine('bad', name + ' failed: ' + (e && e.message ? e.message : e));
      return { ok: false, error: String(e) };
    });
  }
  function report(res, okMsg) {
    if (res && res.ok === false) { logLine('warn', res.error || 'Action failed'); }
    else if (okMsg) { logLine('ok', okMsg); }
    return res;
  }
  function openLink(url) { if (url) { call('open_url', url).then(report); } }

  /* ---------- Status log ---------- */
  function stamp() {
    var d = new Date();
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }
  // level: ok | warn | bad | info
  function logLine(level, msg, when) {
    var t = when || stamp();
    var cls = level === 'info' ? '' : level;
    $('statusMsg').textContent = '[' + t + '] ' + msg;
    var row = el('div', 'logline');
    row.appendChild(el('time', null, t));
    row.appendChild(el('span', cls, msg));
    var panel = $('logPanel');
    panel.appendChild(row);
    while (panel.children.length > 200) { panel.removeChild(panel.firstChild); }
    panel.scrollTop = panel.scrollHeight;
  }
  // One line per log entry, "HH:MM:SS message", in the order shown.
  function logTextOf(panel) {
    return Array.prototype.map.call(panel.querySelectorAll('.logline'), function (row) {
      var t = row.querySelector('time');
      var s = row.querySelector('span');
      return (t ? t.textContent + ' ' : '') + (s ? s.textContent : '');
    }).join('\n');
  }
  // Clipboard API first; a hidden textarea + execCommand fallback for WebViews that block the API.
  function copyText(text, onDone, onFail) {
    function fallback() {
      var box = document.createElement('textarea');
      box.value = text;
      box.setAttribute('readonly', '');
      box.style.position = 'fixed';
      box.style.opacity = '0';
      document.body.appendChild(box);
      box.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      document.body.removeChild(box);
      if (ok) { onDone(); } else { onFail(); }
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(onDone, fallback);
    } else {
      fallback();
    }
  }
  function copyLog() {
    var panel = $('logPanel');
    var text = logTextOf(panel);
    var count = panel.querySelectorAll('.logline').length;
    if (!count) { logLine('info', 'Nothing to copy yet: the status log is empty'); return; }
    copyText(
      text,
      function () { logLine('ok', 'Copied ' + count + ' status log lines to the clipboard'); },
      function () { logLine('bad', 'Could not copy the status log'); }
    );
  }
  // Ctrl+A while the log has focus selects only the log text, not the whole page.
  function selectLogText(panel) {
    var range = document.createRange();
    range.selectNodeContents(panel);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  function setLogOpen(open) {
    $('logPanel').hidden = !open;
    $('logToggle').setAttribute('aria-expanded', String(open));
    $('logToggle').innerHTML = open ? 'Collapse Log &#9650;' : 'Expand Log &#9660;';
    if (open) { $('logPanel').scrollTop = $('logPanel').scrollHeight; }
    resizeCanvases();
  }

  /* ---------- Tracklist (side tabs + table) ---------- */
  function sideTracks(side) { return tracks().filter(function (t) { return t.side === side; }); }
  function activeSide() { return state.cur >= 0 && tracks()[state.cur] ? tracks()[state.cur].side : (sides()[0] || ''); }

  function statusFor(t) {
    if (t.i === state.cur) { return { cls: 'st-now', text: listening() ? 'Now Spinning \u25C0' : 'Last detected' }; }
    if (state.scrobbled[skey(t.i)]) { return { cls: 'st-scrobbled', text: 'Scrobbled \u2713' }; }
    return { cls: 'st-upcoming', text: '' };
  }

  function selectRow(i) {
    state.sel = i;
    if (state.peek) { armPeek(); }
    var rows = $('tracks').children;
    for (var k = 0; k < rows.length; k++) {
      var on = Number(rows[k].dataset.i) === i;
      rows[k].classList.toggle('is-selected', on);
      rows[k].setAttribute('aria-selected', String(on));
    }
  }

  function renderPreview() {
    var box = $('sidePreview');
    var next = sides()[sides().indexOf(state.side) + 1];
    if (!next) { box.hidden = true; return; }
    var bits = sideTracks(next).slice(0, 3).map(function (t) { return t.pos + '. ' + t.title; });
    box.textContent = next + ' Preview: ' + bits.join(' | ');
    box.hidden = false;
  }

  function renderTabs() {
    var box = $('tabs');
    box.textContent = '';
    sides().forEach(function (s) {
      var on = s === state.side;
      var tab = el('button', 'tab', s);
      tab.type = 'button';
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-selected', String(on));
      tab.tabIndex = on ? 0 : -1;
      tab.dataset.side = s;
      tab.addEventListener('click', function () { setSide(s); });
      box.appendChild(tab);
    });
  }

  function renderTracks() {
    var body = $('tracks');
    body.textContent = '';
    renderTabs();
    sideTracks(state.side).forEach(function (t) {
      var st = statusFor(t);
      var row = el('tr', 'trow' + (t.i === state.cur ? ' is-current' : '') + (t.i === state.sel ? ' is-selected' : ''));
      row.tabIndex = 0;
      row.dataset.i = String(t.i);
      row.appendChild(el('td', 'col-num tnum', t.pos + '.'));
      var cell = el('td');
      var wrap = el('div', 'title-wrap');
      var name = el('span', 't', t.title);
      if (t.artist) { name.appendChild(el('span', 'by', ' \u2014 ' + t.artist)); }   // Mixes: every track has its own artist.
      name.title = name.textContent;
      wrap.appendChild(name);
      wrap.appendChild(el('span', 'leader'));
      cell.appendChild(wrap);
      row.appendChild(cell);
      row.appendChild(el('td', 'col-status ' + st.cls, st.text));
      row.addEventListener('click', function () { selectRow(t.i); });
      row.addEventListener('dblclick', function () { manualMatch(t.i); });
      row.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); manualMatch(t.i); }
        else if (e.key === ' ') { e.preventDefault(); selectRow(t.i); }
      });
      body.appendChild(row);
    });
    renderPreview();
    updateSideUI();
  }

  // The list scrolls inside its own box, so bring the playing track into view.
  function showCurrentRow() {
    var row = $('tracks').querySelector('.is-current');
    var box = $('trackScroll');
    if (!row) { box.scrollTop = 0; return; }
    var head = box.querySelector('thead').offsetHeight;   // stays put above the rows
    var top = row.offsetTop - head;
    if (top < box.scrollTop || top + row.offsetHeight > box.scrollTop + box.clientHeight - head) {
      box.scrollTop = top - (box.clientHeight - head - row.offsetHeight) / 2;
    }
  }

  /* ---------- Automatic side following ----------
     state.side = side shown in the table; activeSide() = side of the spinning track.
     The view follows the active side on every detection. Picking another tab is a
     temporary peek that returns by itself (PEEK_MS), on "Back to Side X", or at the
     next detection. */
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
    if (state.side !== activeSide()) { state.side = activeSide(); state.sel = null; renderTracks(); }
    else { updateSideUI(); }
    showCurrentRow();
  }
  function flashSide() {
    ['sideBadge', 'sideChip'].forEach(function (id) {
      var n = $(id);
      n.classList.remove('is-flash');
      void n.offsetWidth;
      n.classList.add('is-flash');
    });
  }
  /* ---------- Following a locked album by its track lengths ---------- */
  function applyFollow(f) {
    state.follow = f && f.state !== 'off' ? f : null;
    if (state.follow) { state.follow.at = Date.now(); }
    updateSideUI();
  }
  function followText() {
    var f = state.follow;
    if (!f || (!listening() && f.state !== 'ended')) { return ''; }
    if (f.state === 'ended' && f.last) { return 'End of the album'; }
    if (f.state === 'ended') { return 'End of ' + f.side + ' \u00B7 double-click the next track as it starts'; }
    var left = Math.max(0, Math.round(f.remaining - (f.state === 'paused' ? 0 : (Date.now() - f.at) / 1000)));
    var time = Math.floor(left / 60) + ':' + ('0' + left % 60).slice(-2);
    if (f.state === 'paused') { return 'Paused \u00B7 ' + time + ' left'; }
    return 'Following \u00B7 ' + (f.last ? 'last track, ' + time + ' left' : 'next track in ' + time);
  }
  function tickFollow() {
    var text = state.peek ? '' : followText();
    $('sideChip').setAttribute('aria-live', text ? 'off' : 'polite');   // Do not read a countdown aloud.
    if (text) { $('sideChip').textContent = text; }
  }

  function updateSideUI() {
    var now = activeSide();
    var known = now && state.cur >= 0;   // before that, the first side is only a guess
    $('sideBadge').textContent = now;
    $('sideBadge').hidden = !known;
    var heard = state.now || (state.unmatched && state.unmatched.waiting);
    var chip = $('sideChip');
    var none = state.looking ? 'Looking up the tracklist\u2026' : heard ? 'No tracklist found' : 'Waiting for a detection';
    $('tabs').setAttribute('data-empty', state.looking || heard ? none : 'No tracklist yet');
    chip.textContent = !now ? none
      : !known && !state.peek ? (state.unmatched ? 'Waiting for your answer' : state.now ? 'Track not on this list' : 'Waiting for a track')
      : state.peek ? 'Viewing ' + state.side + ' \u00B7 now on ' + now
      : 'Now on ' + now + ' \u00B7 auto-follow';
    chip.classList.toggle('is-peek', state.peek);
    tickFollow();
    var back = $('btnFollow');
    back.hidden = !state.peek;
    back.textContent = 'Back to ' + now;
    var tabs = $('tabs').children;
    for (var k = 0; k < tabs.length; k++) {
      var isNow = tabs[k].dataset.side === now && state.cur >= 0;
      tabs[k].classList.toggle('is-now', isNow);
      if (isNow) { tabs[k].title = 'Now spinning'; } else { tabs[k].removeAttribute('title'); }
    }
  }
  function setSide(side) {
    if (side === state.side) { return; }
    state.side = side;
    state.sel = null;
    state.peek = side !== activeSide();
    armPeek();
    renderTracks();
    showCurrentRow();
  }

  /* ---------- Now Spinning card, art column, service pills ---------- */
  function setPill(id, p) {
    var n = $(id);
    n.textContent = p.text + (p.on ? ' \u2713' : '');
    n.classList.toggle('is-off', !p.on);
  }
  function applyServices(s) {
    setPill('pillLastfm', s.lastfm);
    setPill('pillLb', s.listenbrainz);
    setPill('pillDiscord', s.discord);
  }

  // Never leave the previous album's art up while the next one loads.
  var artWanted = '';
  function setArt(url) {
    var want = url || PLACEHOLDER_ART;
    if (want === artWanted) { return; }
    artWanted = want;
    $('art').src = PLACEHOLDER_ART;
    if (want === PLACEHOLDER_ART) { return; }
    var img = new Image();
    img.onload = function () { if (artWanted === want) { $('art').src = want; } };
    img.src = want;
  }

  function updateNow() {
    var n = state.now;
    var t = state.cur >= 0 ? tracks()[state.cur] : null;
    var u = state.unmatched;
    if (u) {
      $('nowHead').textContent = u.waiting ? 'Heard: ' + u.artist + ' \u2014 ' + u.track : 'Listening';
      $('nowTitle').textContent = u.track;
      $('nowAlbum').textContent = u.artist + (u.album ? ' \u2014 ' + u.album : '');
      $('nowSub').textContent = u.waiting ? 'Not in your Discogs collection. Waiting for your answer above.' : 'Not in your Discogs collection. Checking again to be sure\u2026';
      $('discogsLink').hidden = true;
      $('metaFormat').textContent = '\u2014';
      $('metaMatch').textContent = 'Source: Shazam';
      setArt(u.waiting ? u.art_url : '');
      document.title = 'VinylSpin';
      updateSideUI();
      return;
    }
    if (!n) {
      var waiting = state.locked && state.locked.waiting;
      $('nowHead').textContent = 'Now Spinning';
      $('nowTitle').textContent = waiting ? 'Waiting for a track' : 'Nothing detected yet';
      $('nowAlbum').textContent = waiting ? state.locked.artist + ' \u2014 ' + state.locked.title : '';
      $('nowSub').textContent = waiting ? 'Locked to this release. Double-click a track as it starts, or wait for one to be heard.' : '';
      $('discogsLink').hidden = true;
      $('metaFormat').textContent = '\u2014';
      $('metaMatch').textContent = 'Source: \u2014';
      setArt(waiting ? state.locked.art_url : '');
      document.title = 'VinylSpin';
      updateSideUI();
      return;
    }
    $('nowHead').textContent = 'Now Spinning: ' + n.artist + ' \u2014 ' + n.track;
    $('nowTitle').textContent = n.track;
    $('nowAlbum').textContent = n.artist + ' \u2014 ' + n.album + (n.year ? ' (' + n.year + ')' : '');
    $('nowSub').textContent = (t ? t.side + ', Track ' + t.pos : '');
    var link = $('discogsLink');
    link.hidden = !n.discogs_url;
    link.dataset.url = n.discogs_url || '';
    $('discogsText').textContent = (n.closest_match ? 'Closest match on Discogs (#' : 'View release on Discogs (#') + n.release_id + ')';
    $('metaFormat').textContent = n.format || '\u2014';
    $('metaMatch').textContent = 'Source: ' + ({ shazam: 'Shazam', local_fp: 'Local fingerprint', manual: 'Manual match', follow: 'Following the album' }[n.source] || n.source || '\u2014');
    setArt(n.art_url);   // skins never touch the art
    document.title = (listening() ? '\u25CF ' : '') + n.track + ' \u2014 VinylSpin';
    updateSideUI();
  }

  /* ---------- What is playing: vinyl, CD, cassette ---------- */
  function renderMedium() {
    var box = $('medium');
    box.textContent = '';
    state.media.forEach(function (m) {
      var on = m.key === state.medium;
      var b = el('button', null, m.label);
      b.type = 'button';
      b.dataset.key = m.key;
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', String(on));
      b.tabIndex = on ? 0 : -1;
      b.addEventListener('click', function () { pickMedium(m.key); });
      box.appendChild(b);
    });
  }
  function pickMedium(key) { if (key !== state.medium) { call('set_medium', key).then(report); } }
  function applyMedium(key) {
    var hadFocus = $('medium').contains(document.activeElement);
    state.medium = key;
    renderMedium();
    if (hadFocus) { $('medium').querySelector('[aria-checked="true"]').focus(); }
  }

  /* ---------- Not in Discogs: ask before scrobbling ---------- */
  function renderOff(prompt) {
    state.off = prompt || null;
    $('offCard').hidden = !state.off;
    if (!state.off) { return; }
    var p = state.off;
    var name = p.artist + ' \u2014 ' + p.track + (p.album ? ' (' + p.album + ')' : '');
    $('offArt').hidden = !p.art_url;
    if (p.art_url && $('offArt').getAttribute('src') !== p.art_url) { $('offArt').src = p.art_url; }
    $('offName').textContent = name;
    $('offName').title = name;
    var note = p.held === 1 ? '1 track waiting' : p.held + ' tracks waiting';
    if (p.more) { note += ' \u00B7 ' + p.more + ' more album' + (p.more === 1 ? '' : 's') + ' after this one'; }
    note += ' \u00B7 still listening for the next track';
    $('offNote').textContent = note;
  }
  function answerOff(method) {
    if (!state.off) { return; }
    var buttons = [$('offScrobble'), $('offIgnore')];
    buttons.forEach(function (b) { b.disabled = true; });
    call(method, state.off.id).then(function (res) {
      buttons.forEach(function (b) { b.disabled = false; });
      report(res);
    });
  }
  function setMissingCount(n) {
    $('missingBadge').textContent = String(n || 0);
    $('missingBadge').classList.toggle('is-zero', !n);
  }

  function setStatus(status) {
    state.status = status;
    var on = status === 'listening';
    $('btnStart').disabled = status !== 'idle';
    $('btnStopListen').disabled = !on;
    $('btnSample').disabled = !on;
    $('listenPill').classList.toggle('is-idle', !on);
    $('listenText').textContent = status === 'listening' ? 'Listening' : status === 'stopping' ? 'Stopping' : 'Idle';
    $('sigState').textContent = on ? 'Active' : 'Idle';
    $('sigState').className = on ? 'ok' : 'warn';
    if (!on) { state.level = FLAT_DB; }
    renderTracks();
    updateNow();
  }

  /* ---------- Events from Python ---------- */
  function applyTracklist(tl) {
    var changedRecord = (tl ? tl.release_id : null) !== (state.tl ? state.tl.release_id : null);
    state.tl = tl;
    if (!tl) { state.cur = -1; state.side = ''; state.scrobbled = {}; }
    if (changedRecord) { state.scrobbled = {}; clearPeek(); }
    if (tl && sides().indexOf(state.side) < 0) { state.side = sides()[0] || ''; }
    renderTracks();
    if (changedRecord) { showCurrentRow(); }
  }

  // A confirmed detection: follow the spinning track's side automatically.
  function applyNow(n) {
    var prevSide = activeSide();
    var prevCur = state.cur;
    var prevView = state.side;
    state.now = n;
    state.cur = n && n.track_index >= 0 ? n.track_index : -1;
    state.sel = null;
    clearPeek();
    var side = activeSide();
    var changed = side !== state.side || side !== prevSide;
    state.side = side;
    renderTracks();
    updateNow();
    // Not on every event: the same track again must not undo the user's scrolling.
    if (state.cur !== prevCur || side !== prevView) { showCurrentRow(); }
    if (changed && side) {
      logLine('info', side + ' is now spinning \u2014 tracklist switched automatically');
      flashSide();
    }
  }

  function applySync(s) {
    var btn = $('btnSync');
    var line = $('syncLine');
    state.syncing = !!s.running;
    btn.disabled = state.syncing;
    btn.textContent = state.syncing ? 'Syncing\u2026' : 'Sync Discogs';
    if (state.syncing) {
      line.hidden = false;
      line.textContent = (s.total ? s.current + '/' + s.total + ' \u00B7 ' : '') + (s.label || 'Syncing');
    } else {
      line.hidden = true;
      if (s.count != null) { logLine('ok', '[Discogs] ' + (s.username || 'Collection') + ': ' + s.count + ' releases'); }
    }
  }

  function onEvent(msg) {
    var d = msg.data || {};
    switch (msg.event) {
      case 'log': logLine(d.level || 'info', d.message, d.time); break;
      case 'status': setStatus(d.state); break;
      case 'services': applyServices(d); break;
      case 'tracklist': state.looking = !!d.looking; applyTracklist(d.tracklist); break;
      case 'now': state.unmatched = null; applyNow(d); break;
      case 'unmatched': state.unmatched = d; updateNow(); break;
      case 'medium': applyMedium(d.medium); break;
      case 'off_collection':
        renderOff(d.prompt);
        if (!d.prompt && state.unmatched) { state.unmatched = null; updateNow(); }
        break;
      case 'missing': setMissingCount(d.count); break;
      case 'cleared': state.now = null; state.unmatched = null; state.cur = -1; updateNow(); break;
      case 'scrobbled':
        if (state.tl && d.release_id === state.tl.release_id && d.track_index >= 0) {
          state.scrobbled[skey(d.track_index)] = true;
          renderTracks();
        }
        break;
      case 'follow': applyFollow(d); break;
      case 'sync': applySync(d); break;
      case 'locked': state.locked = d; renderLock(); break;
      // A confirmed track (now event) replaces the waiting text via updateNow().
      case 'unlocked': state.locked = null; renderLock(); break;
      default: break;
    }
  }

  /* ---------- User actions ---------- */
  function manualMatch(i) { call('manual_match', i).then(report); }
  function startListening() { call('start_listening').then(report); }
  function stopListening() { call('stop_listening').then(report); }
  function sampleNow() { call('sample_now').then(report); }
  function syncDiscogs() { call('sync_discogs').then(report); }

  function fillInputs(inputs) {
    var sel = $('inputSelect');
    sel.textContent = '';
    ['Line-In', 'Microphone'].forEach(function (g) {
      var rows = (inputs.items || []).filter(function (r) { return r.group === g; });
      if (!rows.length) { return; }
      var og = document.createElement('optgroup');
      og.label = g;
      rows.forEach(function (r) {
        var o = document.createElement('option');
        o.value = r.id;
        o.textContent = r.label;
        og.appendChild(o);
      });
      sel.appendChild(og);
    });
    if (!sel.options.length) {
      var none = document.createElement('option');
      none.textContent = 'No input devices found';
      sel.appendChild(none);
    }
    if (inputs.selected) { sel.value = inputs.selected; }
  }

  /* ---------- Canvas: skin colors and the live signal meter ---------- */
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

  // Level history. The capture is mono, so both lanes show the same level. Flat when idle.
  var feed = { l: [], r: [], cursor: 0, lastWrite: 0, dbTick: -1 };
  (function seedFeed() { for (var i = 0; i < BARS; i++) { feed.l.push(0.02); feed.r.push(0.02); } })();

  function levelToUnit(db) { return clamp((db - MIN_DB) / (0 - MIN_DB), 0.02, 1); }

  function pushFeed(now) {
    if (now - feed.lastWrite < 45) { return; }
    feed.lastWrite = now;
    var u = levelToUnit(state.level);
    feed.l[feed.cursor] = u;
    feed.r[feed.cursor] = u;
    feed.cursor = (feed.cursor + 1) % BARS;
  }

  function drawLane(g, data, top, laneH, W, dpr) {
    var barW = W / BARS;
    var gap = barW >= 3 * dpr ? Math.max(1, Math.round(dpr)) : 0;
    var mid = top + laneH / 2;
    var maxH = Math.max(dpr, laneH);
    for (var i = 0; i < BARS; i++) {
      g.fillStyle = i < feed.cursor ? colors['--wave-played'] : colors['--wave-live'];
      var bh = clamp(data[i] * laneH * 0.9, dpr, maxH);
      var x = Math.floor(i * barW);
      var w = Math.max(1, Math.floor((i + 1) * barW) - x - gap);
      g.fillRect(x, Math.round(mid - bh / 2), Math.min(w, W - x), Math.round(bh));
    }
  }

  function drawWave(now) {
    var c = $('wave');
    if (!c.clientWidth || !c.clientHeight) { return; }
    var dpr = sizeCanvas(c);
    var g = c.getContext('2d');
    var W = c.width, H = c.height;
    pushFeed(now);
    g.clearRect(0, 0, W, H);
    var pad = Math.max(2, Math.round(5 * dpr));
    var laneH = Math.max(dpr * 4, (H - pad * 3) / 2);
    g.globalAlpha = listening() ? 1 : 0.35;
    drawLane(g, feed.l, pad, laneH, W, dpr);
    drawLane(g, feed.r, pad * 2 + laneH, laneH, W, dpr);
    g.globalAlpha = 1;
    var px = Math.round(feed.cursor / BARS * W);
    g.fillStyle = colors['--wave-cursor'];
    g.fillRect(clamp(px, 0, W - Math.max(1, Math.round(dpr))), 0, Math.max(1, Math.round(dpr)), H);
    if (Math.floor(now / 250) !== feed.dbTick) {
      feed.dbTick = Math.floor(now / 250);
      $('dbReadout').textContent = listening() && state.level > FLAT_DB + 1 ? Math.round(state.level) + ' dB' : '-\u221E dB';
    }
  }

  // Poll the level ~20x/s while listening (one cheap call; no event per audio block).
  var polling = false;
  function pollLevel() {
    if (polling || !listening()) { return; }
    polling = true;
    call('get_level').then(function (db) {
      state.level = typeof db === 'number' ? db : FLAT_DB;
      polling = false;
    });
  }

  /* ---------- Skins ---------- */
  function setSkin(name, silent) {
    if (!SKINS[name]) { name = 'midnight-cobalt'; }
    document.documentElement.setAttribute('data-skin', name);
    $('skinSelect').value = name;
    try { localStorage.setItem('vinylspin.skin', name); } catch (e) { /* storage may be blocked */ }
    readColors();   // skins recolor the UI only; album art is never touched
    if (!silent) { logLine('ok', 'Skin changed to ' + SKINS[name]); }
  }

  /* ---------- Missing from Collection modal ---------- */
  function showModal(id) {
    var dlg = $(id);
    if (typeof dlg.showModal === 'function') { dlg.showModal(); } else { dlg.setAttribute('open', ''); }
  }
  function hideModal(id, focusId) {
    var dlg = $(id);
    if (typeof dlg.close === 'function') { dlg.close(); } else { dlg.removeAttribute('open'); }
    if (focusId) { $(focusId).focus(); }
  }

  function selectedKeys() { return Object.keys(state.missingSel).filter(function (k) { return state.missingSel[k]; }); }

  function renderMissing() {
    var box = $('missingList');
    box.textContent = '';
    setMissingCount(state.missing.length);
    var picked = selectedKeys();
    $('missingSearch').disabled = picked.length !== 1;
    $('missingDismiss').disabled = picked.length === 0;
    if (!state.missing.length) { box.appendChild(el('div', 'empty-state', 'Nothing is missing from your collection')); return; }
    state.missing.forEach(function (m) {
      var on = !!state.missingSel[m.key];
      var row = el('div', 'mrow' + (on ? ' is-selected' : ''));
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', String(on));
      row.tabIndex = 0;
      row.appendChild(el('span', 'name', m.artist + ' \u2014 ' + (m.album || m.track)));
      row.appendChild(el('span', 'reason', m.track ? 'Heard: ' + m.track : ''));
      function toggle(e) {
        if (e && (e.ctrlKey || e.metaKey)) { state.missingSel[m.key] = !on; }
        else { state.missingSel = {}; state.missingSel[m.key] = !on; }
        renderMissing();
      }
      row.addEventListener('click', toggle);
      row.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(e); }
      });
      box.appendChild(row);
    });
  }

  function loadMissing() {
    return call('get_missing_records').then(function (rows) {
      state.missing = Array.isArray(rows) ? rows : [];
      renderMissing();
    });
  }
  function openMissing() {
    state.missingSel = {};
    loadMissing().then(function () { showModal('missingDlg'); });
  }
  function dismissMissing() {
    var keys = selectedKeys();
    if (!keys.length) { return; }
    if (!window.confirm('Remove ' + keys.length + ' album(s) from this list?')) { return; }
    call('remove_missing_records', keys).then(function (res) {
      if (res && res.rows) { state.missing = res.rows; state.missingSel = {}; renderMissing(); }
      report(res, 'Removed ' + (res && res.removed || 0) + ' album(s) from Missing from Collection');
    });
  }
  function searchMissing() {
    var m = state.missing.filter(function (r) { return state.missingSel[r.key]; })[0];
    if (m) { call('search_discogs', m.artist, m.album || m.track).then(report); }
  }

  /* ---------- Collection picker + manual lock (Phase 1) ---------- */
  var pick = { rows: [], selected: null, detail: null, timer: null };

  function renderLock() {
    var on = !!state.locked;
    $('lockBadge').hidden = !on;
    if (on) { $('lockText').textContent = 'Locked: ' + state.locked.artist + ' \u2014 ' + state.locked.title; }
    updateNow();
  }

  function pickSearch() {
    var q = $('pickSearch').value;
    call('search_collection', q).then(function (rows) {
      pick.rows = Array.isArray(rows) ? rows : [];
      renderPickResults();
    });
  }

  function renderPickResults() {
    var box = $('pickResults');
    box.textContent = '';
    if (!pick.rows.length) {
      box.appendChild(el('div', 'empty-state', $('pickSearch').value ? 'No matches in your collection' : 'Type to search your collection'));
      return;
    }
    pick.rows.forEach(function (r) {
      var on = pick.selected === r.id;
      var row = el('div', 'mrow' + (on ? ' is-selected' : ''));
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', String(on));
      row.tabIndex = 0;
      var label = r.artist + ' \u2014 ' + r.title;
      row.appendChild(el('span', 'name', label));
      var meta = [r.year, r.format, r.label, r.catno].filter(Boolean).join(' \u00B7 ');
      row.appendChild(el('span', 'reason', meta));
      row.addEventListener('click', function () { pickRelease(r); });
      row.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pickRelease(r); }
      });
      box.appendChild(row);
    });
  }

  // Load the picked release's tracklist into the dialog (no lock yet). Uses the same grouping as the main list.
  function pickRelease(r) {
    pick.selected = r.id;
    renderPickResults();
    call('preview_release', r.id).then(function (tl) {
      pick.detail = tl && tl.tracks ? tl : null;
      $('pickDetail').hidden = !pick.detail;
      $('pickLock').disabled = !pick.detail;
      if (!pick.detail) { logLine('warn', 'That release has no tracklist to lock to'); return; }
      $('pickHead').textContent = pick.detail.artist + ' \u2014 ' + pick.detail.title + (pick.detail.year ? ' (' + pick.detail.year + ')' : '');
      renderPickTracks();
    });
  }

  function renderPickTracks() {
    var body = $('pickTracks');
    body.textContent = '';
    if (!pick.detail) { return; }
    pick.detail.tracks.forEach(function (t) {
      var row = el('tr', 'trow');
      row.tabIndex = 0;
      row.dataset.i = String(t.i);
      row.appendChild(el('td', 'col-num tnum', t.pos + '. ' + t.side));
      row.appendChild(el('td', null, t.title));
      row.addEventListener('dblclick', function () { lockRelease(t.i); });
      row.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); lockRelease(t.i); } });
      body.appendChild(row);
    });
  }

  function lockRelease(trackIndex) {
    if (!pick.selected) { return; }
    var index = typeof trackIndex === 'number' ? trackIndex : null;
    call('lock_release', pick.selected, index).then(function (res) {
      if (res && res.ok) { hideModal('pickDlg', 'btnSettings'); }
      report(res, 'Locked to the selected release');
    });
  }

  function unlockRelease() {
    call('unlock_release').then(function (res) { report(res, 'Unlocked: automatic detection is back on'); });
  }

  function openPicker() {
    pick.selected = null;
    pick.detail = null;
    $('pickDetail').hidden = true;
    $('pickLock').disabled = true;
    $('pickSearch').value = '';
    renderPickResults();
    showModal('pickDlg');
    $('pickSearch').focus();
  }

  /* ---------- Settings modal ---------- */
  var SECRET_FIELDS = { setLfmSecret: 'LASTFM_API_SECRET', setLfmSession: 'LASTFM_SESSION_KEY', setLbToken: 'LISTENBRAINZ_TOKEN', setDiscogsToken: 'DISCOGS_TOKEN' };
  var PLAIN_FIELDS = {
    setLfmUser: 'LASTFM_USERNAME', setLfmKey: 'LASTFM_API_KEY', setDiscogsUser: 'DISCOGS_USERNAME',
    setDiscordId: 'DISCORD_APP_ID', setSample: 'RECORD_SECONDS', setPoll: 'LISTEN_INTERVAL_SEC', setCooldown: 'SCROBBLE_COOLDOWN_SEC'
  };

  function settingsError(msg) {
    var n = $('settingsError');
    n.textContent = msg || '';
    n.hidden = !msg;
  }

  function openSettings() {
    settingsError('');
    $('btnFinishLfm').hidden = true;
    call('get_settings').then(function (s) {
      if (!s || !s.values) { return; }
      Object.keys(PLAIN_FIELDS).forEach(function (id) { $(id).value = s.values[PLAIN_FIELDS[id]] || ''; });
      Object.keys(SECRET_FIELDS).forEach(function (id) {
        var set = !!(s.secrets && s.secrets[SECRET_FIELDS[id]]);
        $(id).value = '';
        $(id).placeholder = set ? '\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022 (saved)' : '';
      });
      showModal('settingsDlg');
      $('setLfmUser').focus();
    });
  }
  function closeSettings() { hideModal('settingsDlg', 'btnSettings'); }

  function saveSettings(e) {
    e.preventDefault();
    var payload = { values: {}, secrets: {} };
    Object.keys(PLAIN_FIELDS).forEach(function (id) { payload.values[PLAIN_FIELDS[id]] = $(id).value; });
    Object.keys(SECRET_FIELDS).forEach(function (id) { payload.secrets[SECRET_FIELDS[id]] = $(id).value; });
    call('save_settings', payload).then(function (res) {
      if (res && res.ok) { closeSettings(); } else { settingsError(res && res.error || 'Could not save settings'); }
    });
  }

  function beginLastfmAuth() {
    settingsError('');
    call('lastfm_begin_auth', $('setLfmKey').value, $('setLfmSecret').value).then(function (res) {
      if (res && res.ok) {
        $('btnFinishLfm').hidden = false;
        logLine('info', 'Approve access on Last.fm in your browser, then click "fetch key"');
      } else { settingsError(res && res.error); }
    });
  }
  function finishLastfmAuth() {
    call('lastfm_finish_auth').then(function (res) {
      if (res && res.ok) {
        $('setLfmSession').value = res.session_key;
        $('btnFinishLfm').hidden = true;
        logLine('ok', 'Last.fm session key fetched \u2014 click Save Settings to keep it');
      } else { settingsError(res && res.error); }
    });
  }

  /* ---------- Animation loop ---------- */
  var lastPoll = 0;
  function frame(now) {
    if (now - lastPoll >= 50) { lastPoll = now; pollLevel(); }
    drawWave(now);
    requestAnimationFrame(frame);
  }

  /* ---------- Wiring ---------- */
  function on(id, ev, fn) { $(id).addEventListener(ev, fn); }

  function bind() {
    on('btnStart', 'click', startListening);
    on('btnStopListen', 'click', stopListening);
    on('btnSample', 'click', sampleNow);
    on('btnSync', 'click', syncDiscogs);
    on('btnRefresh', 'click', function () { call('refresh_inputs').then(function (r) { if (r && r.items) { fillInputs(r); } }); });
    on('inputSelect', 'change', function (e) { call('select_input', e.target.value).then(report); });
    on('btnFollow', 'click', followNow);
    on('skinSelect', 'change', function (e) { setSkin(e.target.value); });
    // Opening the log or a question card shrinks the list: keep the playing track in view.
    new ResizeObserver(function () {
      if (state.cur >= 0 && !state.peek) { showCurrentRow(); }
    }).observe($('trackScroll'));
    on('logToggle', 'click', function () { setLogOpen($('logPanel').hidden); });
    on('logCopy', 'click', copyLog);
    $('logPanel').tabIndex = 0;  // Focusable so Ctrl+A can be scoped to the log.
    on('logPanel', 'keydown', function (e) {
      if ((e.ctrlKey || e.metaKey) && (e.key === 'a' || e.key === 'A')) {
        e.preventDefault();
        selectLogText(this);
      }
    });
    $('tabs').addEventListener('keydown', function (e) {
      var d = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
      if (!d) { return; }
      var s = sides()[sides().indexOf(state.side) + d];
      if (s) { setSide(s); var t = $('tabs').querySelector('[data-side="' + s + '"]'); if (t) { t.focus(); } }
    });

    on('lnkInfo', 'click', function () { var n = state.now; if (n && n.discogs_url) { openLink(n.discogs_url); } else { logLine('info', 'No active release yet'); } });
    on('lnkMatch', 'click', function () { logLine('info', 'Manual match: double-click a track in the list to confirm it'); });
    on('lnkLastfm', 'click', function () { call('open_lastfm_profile').then(report); });
    on('discogsLink', 'click', function (e) { e.preventDefault(); openLink(this.dataset.url); });
    on('btnCoffee', 'click', function (e) { e.preventDefault(); openLink(state.coffeeUrl || 'https://buymeacoffee.com/CelestialGarlic'); });
    on('btnGetLbToken', 'click', function (e) { e.preventDefault(); openLink('https://listenbrainz.org/settings/'); });
    on('btnGetDiscogsToken', 'click', function (e) { e.preventDefault(); openLink('https://www.discogs.com/settings/developers'); });
    on('btnOpenDataFolder', 'click', function () { call('open_data_folder').then(report); });
    on('btnGetLfmSession', 'click', beginLastfmAuth);
    on('btnFinishLfm', 'click', finishLastfmAuth);

    on('medium', 'keydown', function (e) {
      var d = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0;
      if (!d || !state.media.length) { return; }
      e.preventDefault();
      var keys = state.media.map(function (m) { return m.key; });
      pickMedium(keys[(keys.indexOf(state.medium) + d + keys.length) % keys.length]);
    });
    on('offScrobble', 'click', function () { answerOff('scrobble_off_collection'); });
    on('offIgnore', 'click', function () { answerOff('ignore_off_collection'); });
    on('offFind', 'click', function () { if (state.off) { call('search_discogs', state.off.artist, state.off.album || state.off.track).then(report); } });

    on('pickBtn', 'click', openPicker);
    on('unlockBtn', 'click', unlockRelease);
    on('pickSearch', 'input', function () { clearTimeout(pick.timer); pick.timer = setTimeout(pickSearch, 180); });
    on('pickLock', 'click', function () { lockRelease(null); });
    on('pickClose', 'click', function () { hideModal('pickDlg', 'pickBtn'); });
    on('pickDone', 'click', function () { hideModal('pickDlg', 'pickBtn'); });
    on('pickDlg', 'click', function (e) { if (e.target === e.currentTarget) { hideModal('pickDlg', 'pickBtn'); } });

    on('missingBtn', 'click', openMissing);
    on('missingClose', 'click', function () { hideModal('missingDlg', 'missingBtn'); });
    on('missingDone', 'click', function () { hideModal('missingDlg', 'missingBtn'); });
    on('missingSearch', 'click', searchMissing);
    on('missingDismiss', 'click', dismissMissing);
    on('missingDlg', 'click', function (e) { if (e.target === e.currentTarget) { hideModal('missingDlg', 'missingBtn'); } });

    on('btnSettings', 'click', openSettings);
    on('settingsClose', 'click', closeSettings);
    on('settingsCancel', 'click', closeSettings);
    on('settingsForm', 'submit', saveSettings);
    on('settingsDlg', 'click', function (e) { if (e.target === e.currentTarget) { closeSettings(); } });

    setInterval(tickFollow, 1000);
    window.addEventListener('resize', resizeCanvases);
    if (typeof ResizeObserver === 'function') { new ResizeObserver(resizeCanvases).observe($('wave')); }
  }

  /* ---------- Startup ---------- */
  function hydrate(s) {
    fillInputs(s.inputs || {});
    applyServices(s.services);
    state.coffeeUrl = s.coffee_url || '';
    state.scrobbled = {};
    state.locked = s.locked || null;
    renderLock();
    applyFollow(s.follow);
    state.tl = s.tracklist || null;
    state.now = s.now || null;
    state.cur = state.now && state.now.track_index >= 0 ? state.now.track_index : -1;
    state.side = activeSide();
    (s.log || []).forEach(function (l) { logLine(l.level || 'info', l.message, l.time); });
    applySync(s.sync || { running: false });
    setMissingCount(s.missing_count);
    renderOff(s.off_collection);
    state.media = s.media || [];
    state.medium = s.medium || '';
    renderMedium();
    setStatus(s.status || 'idle');
  }

  function start(api) {
    bridge = api;
    call('ready').then(function (s) {
      if (s && s.inputs) { hydrate(s); } else { logLine('bad', 'Backend did not answer'); }
    });
  }

  function init() {
    var saved = null;
    try { saved = localStorage.getItem('vinylspin.skin'); } catch (e) { saved = null; }
    setSkin(saved || 'midnight-cobalt', true);
    bind();
    window.VinylBridge = { onEvent: onEvent };
    setStatus('idle');
    resizeCanvases();
    requestAnimationFrame(frame);

    if (window.pywebview && window.pywebview.api) { start(window.pywebview.api); }
    else {
      window.addEventListener('pywebviewready', function () { start(window.pywebview.api); });
      // Plain browser (layout review only): no backend arrives, so use the mock.
      setTimeout(function () { if (!bridge) { start(window.VinylMock.create(onEvent)); } }, 600);
    }
  }

  /* ---------- Browser-only mock (never used inside the desktop app) ---------- */
  window.VinylMock = {
    create: function (emit) {
      var tl = { release_id: 1, artist: 'Pink Floyd', title: 'The Dark Side of the Moon', year: 1973, sides: ['Side A', 'Side B'], tracks: [] };
      [['Speak to Me / Breathe', 'A'], ['On the Run', 'A'], ['Time', 'A'], ['The Great Gig in the Sky', 'A'],
       ['Money', 'B'], ['Us and Them', 'B'], ['Any Colour You Like', 'B'], ['Brain Damage', 'B'], ['Eclipse', 'B']].forEach(function (r, i) {
        tl.tracks.push({ i: i, side: 'Side ' + r[1], pos: r[1] + (i < 4 ? i + 1 : i - 3), title: r[0] });
      });
      var status = 'idle';
      var level = FLAT_DB;
      var medium = 'vinyl';
      var samples = 0;   // every second Sample Now shows the "not in Discogs" card
      setInterval(function () { level = status === 'listening' ? -30 + Math.random() * 14 : FLAT_DB; }, 80);
      function svc() { var on = status === 'listening'; return { lastfm: { on: true, text: 'Last.fm: Scrobbling' }, listenbrainz: { on: true, text: 'ListenBrainz: Scrobbling' }, discord: { on: on, text: on ? 'Discord RPC: Active' : 'Discord RPC: Idle' } }; }
      function ok() { return { ok: true }; }
      return {
        ready: function () { return { inputs: { items: [{ id: '2', label: '[2] Line In (Behringer UCA202) (MME, 2ch)', group: 'Line-In' }, { id: '1', label: '[1] Microphone Array (MME, 2ch)', group: 'Microphone' }], selected: '2' }, status: status, media: [{ key: 'vinyl', label: 'Vinyl' }, { key: 'cd', label: 'CD' }, { key: 'cassette', label: 'Cassette' }], medium: medium, off_collection: null, services: svc(), tracklist: null, now: null, sync: { running: false }, missing_count: 1, log: [{ time: stamp(), level: 'info', message: 'Browser preview: mock backend' }] }; },
        refresh_inputs: function () { return this.ready().inputs; },
        select_input: ok,
        set_medium: function (key) { medium = key; emit({ event: 'medium', data: { medium: key } }); return ok(); },
        scrobble_off_collection: function () { emit({ event: 'off_collection', data: { prompt: null } }); return ok(); },
        ignore_off_collection: function () { emit({ event: 'off_collection', data: { prompt: null } }); return ok(); },
        start_listening: function () { status = 'listening'; emit({ event: 'status', data: { state: status } }); emit({ event: 'services', data: svc() }); return ok(); },
        stop_listening: function () { status = 'idle'; emit({ event: 'status', data: { state: status } }); emit({ event: 'services', data: svc() }); return ok(); },
        sample_now: function () {
          samples += 1;
          if (samples % 2 === 0) { emit({ event: 'off_collection', data: { prompt: { id: 1, artist: 'Slowdive', track: 'Alison', album: 'Souvlaki', held: 2, more: 1 } } }); emit({ event: 'missing', data: { count: 2 } }); return ok(); }
          emit({ event: 'tracklist', data: { tracklist: tl } });
          emit({ event: 'now', data: { artist: tl.artist, track: 'Money', album: tl.title, year: 1973, format: 'LP, Album', release_id: 1, discogs_url: 'https://www.discogs.com/release/1', art_url: '', source: 'shazam', track_index: 4, side: 'Side B' } });
          return ok();
        },
        manual_match: function (i) { emit({ event: 'now', data: { artist: tl.artist, track: tl.tracks[i].title, album: tl.title, year: 1973, format: 'LP, Album', release_id: 1, discogs_url: 'https://www.discogs.com/release/1', art_url: '', source: 'manual', track_index: i, side: tl.tracks[i].side } }); emit({ event: 'scrobbled', data: { release_id: 1, track_index: i } }); return ok(); },
        sync_discogs: function () { emit({ event: 'sync', data: { running: true, current: 3, total: 10, label: 'Fetching tracklists' } }); setTimeout(function () { emit({ event: 'sync', data: { running: false, count: 144, username: 'mock' } }); }, 1500); return ok(); },
        get_level: function () { return level; },
        search_collection: function () { return []; },
        preview_release: function () { return null; },
        lock_release: ok,
        unlock_release: ok,
        get_missing_records: function () { return [{ key: 'a', artist: 'Radiohead', album: 'OK Computer', track: 'Airbag', first_spun: '' }]; },
        remove_missing_records: function () { return { ok: true, removed: 1, rows: [] }; },
        get_settings: function () { return { values: { RECORD_SECONDS: '12', LISTEN_INTERVAL_SEC: '15', SCROBBLE_COOLDOWN_SEC: '240', DISCORD_APP_ID: '1' }, secrets: { DISCOGS_TOKEN: true } }; },
        save_settings: ok, open_url: ok, open_data_folder: ok, open_lastfm_profile: ok, search_discogs: ok,
        lastfm_begin_auth: ok, lastfm_finish_auth: function () { return { ok: true, session_key: 'mock-session-key' }; }
      };
    }
  };

  init();
})();
