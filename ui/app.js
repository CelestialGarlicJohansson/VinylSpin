/* ==========================================================================
   VinylSpin UI. In the desktop app (pywebview) every action goes through
   window.pywebview.api.* and every update arrives via VinylBridge.onEvent().
   Opened in a plain browser there is no backend, so a tiny mock (see the
   bottom of this file) stands in so the layout can still be reviewed.
   VinylSpin listens to a record. Only music files are played here, by
   player.js: state.medium is 'files' then, and nothing is listened to.
   ========================================================================== */
(function () {
  'use strict';

  var SKINS = ['midnight-cobalt', 'classic-slate', 'dark-olive'];   // the first is the default
  var PEEK_MS = 20000;
  var BARS = 150;
  var FLAT_DB = -120;
  var MIN_DB = -60;   // meter floor: anything quieter draws as a minimal bar
  var PLACEHOLDER_ART = 'data:image/svg+xml;utf8,' + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="#0b0b0b"/>' +
    '<circle cx="50" cy="50" r="42" fill="#151515" stroke="#2a2a2a"/><circle cx="50" cy="50" r="30" fill="none" stroke="#222"/>' +
    '<circle cx="50" cy="50" r="14" fill="#3a4a6b"/><circle cx="50" cy="50" r="2.5" fill="#0b0b0b"/></svg>');

  // Picker icons by format key. A format without one just shows its label. Parts marked "turns" spin while listening.
  var MEDIUM_ICONS = {
    vinyl: '<g class="turns"><circle cx="24" cy="24" r="21" class="fill"/><circle cx="24" cy="24" r="21"/><path d="M24 9a15 15 0 0 1 15 15M24 39A15 15 0 0 1 9 24M24 14a10 10 0 0 1 10 10M24 34a10 10 0 0 1-10-10"/><circle cx="24" cy="24" r="6" class="solid"/></g>',
    cd: '<g class="turns"><circle cx="24" cy="24" r="21"/><path d="m27.5 17.5 7-12.500a21 21 0 0 1 8 8L30.5 20.500ZM20.5 30.500l-7 12.500a21 21 0 0 1-8-8L17.5 27.500Z" class="fill"/><circle cx="24" cy="24" r="7.5"/><circle cx="24" cy="24" r="2.5"/></g>',
    cassette: '<rect x="3" y="9" width="42" height="30" rx="4" class="fill"/><rect x="3" y="9" width="42" height="30" rx="4"/><path d="m12 39 3-7h18l3 7M10 15h28"/><g class="turns"><circle cx="16" cy="24" r="4.5"/><path d="M16 19.500v9"/></g><g class="turns"><circle cx="32" cy="24" r="4.5"/><path d="M32 19.500v9"/></g><path d="M22 24h4"/>',
    files: '<path d="M9 4h20l10 10v30H9Z" class="fill"/><path d="M9 4h20l10 10v30H9ZM29 4v10h10"/><path d="M20 35V23l10-2.500V32"/><circle cx="17.500" cy="35" r="2.500" class="solid"/><circle cx="27.500" cy="32" r="2.500" class="solid"/>'
  };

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
  function clock(s) { s = Math.max(0, Math.floor(s)); return Math.floor(s / 60) + ':' + pad2(s % 60); }
  function dash() { return Array.prototype.filter.call(arguments, Boolean).join(' \u2014 '); }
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
    learned: null,         // {release_id, title, learned, total, available} of the last locked album; outlives the lock
    syncing: false,
    showGuide: false,      // tutorial on the main screen while there is nothing to show; the backend remembers it
    coffeeUrl: '',
    unmatched: null,       // heard but not confirmed, shown while nothing else is playing
    looking: false,        // a tracklist is being looked up on Discogs
    off: null,             // unanswered record that is not in Discogs: {id, artist, track, album, art_url, held, more}
    missing: [],
    missingSel: {}         // key -> true
  };
  var bridge = null;       // real pywebview api, or the mock
  var peekTimer = null;
  var player = null;       // plays music files (player.js)

  function listening() { return state.status === 'listening'; }
  function filesMode() { return state.medium === 'files'; }
  function playing() { return filesMode() && player.state().playing; }
  function live() { return filesMode() ? playing() : listening(); }   // There is sound to show.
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
    if (t.i === state.cur) { return { cls: 'st-now', text: filesMode() ? (playing() ? 'Playing \u25C0' : 'Paused') : listening() ? 'Now Spinning \u25C0' : 'Last detected' }; }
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
      row.addEventListener('dblclick', function () { useTrack(t.i); });
      row.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); useTrack(t.i); }
        else if (e.key === ' ' && !filesMode()) { e.preventDefault(); selectRow(t.i); }   // Files: play or pause, see bind().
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
  // "End of the album" is about the previous album once something else plays.
  function dropEnded() {
    if (state.follow && state.follow.state === 'ended') { state.follow = null; }
  }
  function followText() {
    var f = state.follow;
    if (!f || (!listening() && f.state !== 'ended')) { return ''; }
    if (f.state === 'ended' && f.last) { return 'End of the album'; }
    if (f.state === 'ended') { return 'End of ' + f.side + ' \u00B7 double-click the next track as it starts'; }
    if (f.remaining === null) { return (f.state === 'paused' ? 'Paused' : f.last ? 'Last track' : 'Double-click the next track as it starts'); }
    var left = Math.max(0, Math.round(f.remaining - (f.state === 'paused' ? 0 : (Date.now() - f.at) / 1000)));
    var time = Math.floor(left / 60) + ':' + ('0' + left % 60).slice(-2);
    if (f.state === 'paused') { return 'Paused \u00B7 ' + time + ' left'; }
    return 'Following \u00B7 ' + (f.last ? 'last track, ' + time + ' left' : 'next track in ' + time);
  }
  function tickFollow() {
    var text = state.peek ? '' : followText();
    $('sideChip').setAttribute('aria-live', text ? 'off' : 'polite');   // Do not read a countdown aloud.
    if (text) { $('sideChip').textContent = text; }
    $('miniLine').textContent = miniText();
  }
  // Very low windows have no tracklist. This line stands in for it (styles.css shows it only there).
  function miniText() {
    var t = tracks()[state.cur];
    var next = t && tracks()[state.cur + 1];
    var follow = followText();
    if (state.unmatched) { return ''; }
    if (/double-click/i.test(follow)) { return follow + '. Make the window taller to see the tracks.'; }
    if (follow) { return follow; }
    if (state.locked && listening() && !t) { return 'Not found yet? Make the window taller and double-click the track that is playing.'; }
    if (next) { return 'Next' + (next.side !== t.side ? ' on ' + next.side : '') + ': ' + next.pos + '. ' + next.title; }
    if (t) { return 'Last track'; }
    if (filesMode()) { return state.tl ? '' : 'Open a folder with music, or drop it on this window.'; }
    return state.now || state.off ? '' : listening() ? 'Play your music. VinylSpin finds it by itself.' : 'Press Start and play your music.';
  }

  function updateSideUI() {
    var now = activeSide();
    var known = now && state.cur >= 0;   // before that, the first side is only a guess
    $('sideBadge').textContent = now;
    $('sideBadge').hidden = !known || (filesMode() && sides().length < 2);
    var heard = state.now || (state.unmatched && state.unmatched.waiting);
    var chip = $('sideChip');
    var none = filesMode() ? 'No music open' : state.looking ? 'Looking up the tracklist\u2026' : heard ? 'No tracklist found' : 'Waiting for a detection';
    $('tabs').setAttribute('data-empty', filesMode() ? 'Open a folder with music, or drop it on this window' : state.looking || heard ? none : 'No tracklist yet');
    chip.textContent = !now ? none
      : filesMode() && !state.peek ? (known ? 'Track ' + (state.cur + 1) + ' of ' : 'Tracks: ') + tracks().length
      : !known && !state.peek ? (state.unmatched ? 'Waiting for your answer' : state.now ? 'Track not on this list' : 'Waiting for a track')
      : state.peek ? 'Viewing ' + state.side + ' \u00B7 now on ' + now
      : 'Now on ' + now + ' \u00B7 auto-follow';
    chip.classList.toggle('is-peek', state.peek);
    tickFollow();
    renderTeach();
    var back = $('btnFollow');
    back.hidden = !state.peek;
    back.textContent = 'Back to ' + now;
    var tabs = $('tabs').children;
    for (var k = 0; k < tabs.length; k++) {
      var isNow = tabs[k].dataset.side === now && state.cur >= 0;
      tabs[k].classList.toggle('is-now', isNow);
      if (isNow) { tabs[k].title = filesMode() ? 'Now playing' : 'Now spinning'; } else { tabs[k].removeAttribute('title'); }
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
    if (!n && filesMode()) {
      $('nowHead').textContent = 'Now Playing';
      $('nowTitle').textContent = 'Nothing playing yet';
      $('nowAlbum').textContent = state.tl ? dash(state.tl.artist, state.tl.title) : '';
      $('nowSub').textContent = state.tl ? 'Press Start, or double-click a track.' : 'Open a folder with music, or drop it on this window.';
      $('discogsLink').hidden = true;
      $('metaFormat').textContent = '\u2014';
      $('metaMatch').textContent = 'Source: Your files';
      setArt(state.cover);
      document.title = 'VinylSpin';
      updateSideUI();
      return;
    }
    if (!n) {
      var waiting = state.locked;   // the lock badge has no album name, so it is always shown here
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
    $('nowHead').textContent = (filesMode() ? 'Now Playing: ' : 'Now Spinning: ') + dash(n.artist, n.track);
    $('nowTitle').textContent = n.track;
    $('nowAlbum').textContent = dash(n.artist, n.album) + (n.year ? ' (' + n.year + ')' : '');
    $('nowSub').textContent = !t ? '' : (filesMode() && sides().length < 2 ? '' : t.side + ', ') + 'Track ' + t.pos;
    var link = $('discogsLink');
    link.hidden = !n.discogs_url;
    link.dataset.url = n.discogs_url || '';
    $('discogsText').textContent = (n.closest_match ? 'Closest match on Discogs (#' : 'View release on Discogs (#') + n.release_id + ')';
    $('metaFormat').textContent = n.format || '\u2014';
    $('metaMatch').textContent = 'Source: ' + ({ shazam: 'Shazam', learned: 'Learned album', manual: 'Manual match', follow: 'Following the album', files: 'Your files' }[n.source] || n.source || '\u2014');
    setArt(n.art_url);   // skins never touch the art
    document.title = (live() ? '\u25CF ' : '') + n.track + ' \u2014 VinylSpin';
    updateSideUI();
  }

  /* ---------- What is playing: vinyl, CD, cassette, files ---------- */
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
      if (MEDIUM_ICONS[m.key]) {
        b.insertAdjacentHTML('afterbegin', '<svg viewBox="0 0 48 48" aria-hidden="true">' + MEDIUM_ICONS[m.key] + '</svg>');
      }
      box.appendChild(b);
    });
  }
  function pickMedium(key) { if (key !== state.medium) { call('set_medium', key).then(report); } }
  function applyMedium(key) {
    var hadFocus = $('medium').contains(document.activeElement);
    var wasFiles = filesMode();
    state.medium = key;
    if (wasFiles && !filesMode()) { player.leave(); }
    renderMedium();
    renderFilesMode();
    if (hadFocus) { $('medium').querySelector('[aria-checked="true"]').focus(); }
  }

  /* ---------- The player for music files ---------- */
  function renderFilesMode() {
    $('app').classList.toggle('is-files', filesMode());
    setStatus(state.status);
    renderPosition();
  }
  function applyFiles(d) {
    state.cover = d.album ? d.album.covers[0] : '';
    player.load(d.album);
    if (d.play && d.album) { player.playAt(0); }
  }
  function playerChanged() {
    if (!filesMode()) { return; }
    if (!playing()) { setBpm(null, false); }
    renderFilesMode();
  }
  var dragging = false;    // The knob of the position is held, so it does not follow the music.
  function fillSlider(s) { s.style.setProperty('--done', 100 * s.value / s.max + '%'); }
  function renderPosition() {
    var s = player.state(), bar = $('seek');
    bar.disabled = s.index < 0;
    bar.max = Math.max(1, Math.floor(s.length));
    if (!dragging) { bar.value = s.position; }
    fillSlider(bar);
    $('playedTime').textContent = clock(bar.value);
    $('trackTime').textContent = clock(s.length);
    bar.setAttribute('aria-valuetext', clock(bar.value) + ' of ' + clock(s.length));
  }
  function openFolder() {
    call('open_music_folder').then(report);   // Opening it also starts it, see applyFiles().
  }
  function playFiles() { if (player.state().open) { player.resume(); } else { openFolder(); } }
  function playOrPause() { if (playing()) { player.pause(); } else { playFiles(); } }
  function setVolume(percent) {
    $('volume').value = percent;
    fillSlider($('volume'));
    player.setVolume(percent / 100);
  }
  var dropTimer = null;    // "dragover" comes all the time while something is held over the window.
  function draggedOver(e) {
    if (Array.prototype.indexOf.call(e.dataTransfer.types, 'Files') < 0) { return; }
    e.preventDefault();
    $('app').classList.add('is-drop');
    clearTimeout(dropTimer);
    dropTimer = setTimeout(function () { $('app').classList.remove('is-drop'); }, 300);
  }

  /* ---------- Not in Discogs: ask before scrobbling ---------- */
  function renderOff(prompt) {
    state.off = prompt || null;
    $('offCard').hidden = !state.off;
    tickFollow();
    renderTeach();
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
    var on = live();
    var files = filesMode();
    $('btnStart').disabled = files ? on : status !== 'idle';
    $('btnStart').title = files ? 'Play' : 'Start Listening';
    $('btnStopListen').disabled = !on;
    $('btnStopListen').title = files ? 'Pause' : 'Stop Listening';
    $('btnSample').disabled = !on || files;
    $('btnPlay').classList.toggle('is-playing', on);
    $('btnPlay').title = on ? 'Pause' : 'Play';
    $('btnPlay').setAttribute('aria-label', $('btnPlay').title);
    var s = player.state();
    $('btnPrev').disabled = s.index < 0;
    $('btnNext').disabled = s.index < 0 || s.index + 1 >= s.count;
    $('listenPill').classList.toggle('is-idle', !on);
    $('medium').classList.toggle('is-live', on);
    renderPrintsFolder();
    $('listenText').textContent = files ? (on ? 'Playing' : s.index >= 0 ? 'Paused' : 'Idle')
      : status === 'listening' ? 'Listening' : status === 'stopping' ? 'Stopping' : 'Idle';
    if (!on) { state.level = FLAT_DB; setSignal('idle'); setBpm(null, false); }
    renderTracks();
    updateNow();
  }

  /* ---------- Events from Python ---------- */
  function applyTracklist(tl) {
    var changedRecord = (tl ? tl.release_id : null) !== (state.tl ? state.tl.release_id : null);
    state.tl = tl;
    if (!tl) { state.cur = -1; state.side = ''; state.scrobbled = {}; }
    if (changedRecord) { state.scrobbled = {}; clearPeek(); dropEnded(); }
    if (tl && sides().indexOf(state.side) < 0) { state.side = sides()[0] || ''; }
    renderTracks();
    renderLearned();
    if (changedRecord) { showCurrentRow(); }
  }

  // A confirmed detection: follow the spinning track's side automatically.
  function applyNow(n) {
    var prevSide = activeSide();
    var prevCur = state.cur;
    var prevView = state.side;
    dropEnded();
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
    if (changed && side && !filesMode()) {
      logLine('info', side + ' is now spinning \u2014 tracklist switched automatically');
      flashSide();
    }
  }

  function applySync(s) {
    state.syncing = !!s.running;
    $('btnSync').disabled = state.syncing;
    $('btnSync').title = state.syncing && s.label || 'Sync Discogs';
    $('syncIdle').hidden = state.syncing;
    $('syncBusy').hidden = !state.syncing;
    $('syncCount').textContent = s.total ? s.current + '/' + s.total : '\u2026';
    if (!state.syncing && s.count != null) { logLine('ok', '[Discogs] ' + (s.username || 'Collection') + ': ' + s.count + ' releases'); }
  }

  function onEvent(msg) {
    var d = msg.data || {};
    switch (msg.event) {
      case 'log': logLine(d.level || 'info', d.message, d.time); break;
      case 'status': setStatus(d.state); break;
      case 'services': applyServices(d); break;
      case 'inputs': fillInputs(d); break;
      case 'tracklist': state.looking = !!d.looking; applyTracklist(d.tracklist); break;
      case 'now': state.unmatched = null; applyNow(d); break;
      case 'unmatched': state.unmatched = d; updateNow(); break;
      case 'medium': applyMedium(d.medium); break;
      case 'files': applyFiles(d); break;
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
      case 'locked': state.locked = state.learned = d; renderLock(); break;
      // A confirmed track (now event) replaces the waiting text via updateNow().
      case 'learned': applyLearned(d); break;
      case 'unlocked': state.locked = null; renderLock(); break;
      default: break;
    }
  }

  /* ---------- User actions ---------- */
  function useTrack(i) { if (filesMode()) { player.playAt(i); } else { call('manual_match', i).then(report); } }
  function startListening() { if (filesMode()) { playFiles(); } else { call('start_listening').then(report); } }
  function stopListening() { if (filesMode()) { player.pause(); } else { call('stop_listening').then(report); } }
  function sampleNow() { call('sample_now').then(report); }
  function syncDiscogs() { call('sync_discogs').then(report); }

  function fillInputs(inputs) {
    var sel = $('inputSelect');
    sel.textContent = '';
    ['Line-In', 'Microphones and other inputs'].forEach(function (g) {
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
    g.globalAlpha = live() ? 1 : 0.35;
    drawLane(g, feed.l, pad, laneH, W, dpr);
    drawLane(g, feed.r, pad * 2 + laneH, laneH, W, dpr);
    g.globalAlpha = 1;
    var px = Math.round(feed.cursor / BARS * W);
    g.fillStyle = colors['--wave-cursor'];
    g.fillRect(clamp(px, 0, W - Math.max(1, Math.round(dpr))), 0, Math.max(1, Math.round(dpr)), H);
    if (Math.floor(now / 250) !== feed.dbTick) {
      feed.dbTick = Math.floor(now / 250);
      if (filesMode()) { renderPosition(); }
      $('dbReadout').textContent = live() && state.level > FLAT_DB + 1 ? Math.round(state.level) + ' dB' : '-\u221E dB';
    }
  }

  // What arrives from the input. "Listening" alone does not mean that there is sound.
  var SIGNALS = { active: ['Active', 'ok'], silent: ['Silent', 'warn'], none: ['No input', 'bad'], idle: ['Idle', 'warn'] };
  function setSignal(name) {
    var s = SIGNALS[name] || SIGNALS.idle;
    if ($('sigState').textContent === s[0]) { return; }
    $('sigState').textContent = s[0];
    $('sigState').className = s[1];
  }

  // The tempo as it is heard, so it follows the pitch fader. bpm: null = not known (yet).
  function setBpm(bpm, canFlip) {
    var text = bpm ? bpm.toFixed(1) : '\u2013';
    var b = $('bpmReadout');
    if ($('bpmValue').textContent === text && b.disabled === !canFlip) { return; }
    $('bpmValue').textContent = text;
    b.disabled = !canFlip;
    b.classList.toggle('is-unknown', !bpm);
    b.title = canFlip ? 'The same beat can be counted as ' + (bpm > 125 ? bpm / 2 : bpm * 2).toFixed(1) + ' BPM. Click to switch.'
      : bpm ? 'Speed of the music as it plays now' : 'Shows the speed once a steady beat was heard for about 10 seconds';
  }
  function flipBpm() { call('flip_bpm').then(function (r) { if (report(r).ok) { setBpm(r.bpm, r.bpm_flip); } }); }

  // Poll the level ~20x/s while listening (one cheap call; no event per audio block).
  var polling = false;
  function pollLevel() {
    if (playing()) {
      state.level = player.level();
      setSignal(state.level > FLAT_DB ? 'active' : 'silent');
      return;
    }
    if (polling || !listening()) { return; }
    polling = true;
    call('get_level').then(function (r) {
      polling = false;
      if (!listening()) { return; }   // stopped meanwhile
      state.level = r && typeof r.db === 'number' ? r.db : FLAT_DB;
      setSignal(r && r.signal);
      setBpm(r && r.bpm, r && r.bpm_flip);
    });
  }

  /* ---------- Skins ---------- */
  function setSkin(name) {
    document.documentElement.dataset.skin = SKINS.indexOf(name) < 0 ? SKINS[0] : name;
    readColors();   // skins recolor the UI only; album art is never touched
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
    if (on) { $('lockBadge').title = 'Locked to ' + state.locked.artist + ' \u2014 ' + state.locked.title + '. Other releases are ignored.'; }
    renderLearned();
    updateNow();
  }
  // The last track is saved just after the lock ended with the album, so this does not depend on the lock.
  function renderLearned() {
    var l = state.learned;
    var on = !!(l && l.total && state.tl && state.tl.release_id === l.release_id);
    $('learnBox').hidden = !on;
    if (!on) { return; }
    var missing = l.available === false;
    $('learnCount').textContent = missing ? 'Fingerprint folder not found' : 'Learned ' + l.learned + ' of ' + l.total;
    $('learnFill').style.width = (missing ? 0 : 100 * l.learned / l.total) + '%';
    $('learnBox').classList.toggle('is-done', !missing && l.learned === l.total);
    $('forgetBtn').hidden = missing || !l.learned;
  }
  function applyLearned(d) {
    var l = state.learned;
    if (!l || l.release_id !== d.release_id) { return; }
    l.learned = d.learned;
    l.total = d.total;
    l.available = d.available;
    renderLearned();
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

  function forgetAlbum() {
    var l = state.learned;
    if (!l || !window.confirm('Forget the ' + l.learned + ' learned track(s) of \u201C' + l.title + '\u201D? VinylSpin learns them again when you play the album.')) { return; }
    call('forget_album', l.release_id).then(function (res) { report(res, 'Forgot the learned tracks'); });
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

  /* ---------- Tutorial ----------
     Written once, in the dialog. The start screen shows a copy of it while there is no tracklist.
     Two tabs: Quick Start is all most people need, Deep Cuts is about locking and learning. */
  var GUIDE_STEP_MS = 8000;
  var dialogGuide = null;
  var mainGuide = null;
  var guideOpener = null;
  function makeGuide(root) {
    var g = { root: root, tabs: root.querySelectorAll('.guide-tabs .tab'), tab: 'quick', step: 1, timer: null };
    g.tabs.forEach(function (t, i) {
      t.addEventListener('click', function () { playGuide(g, t.dataset.tab); });
      t.addEventListener('keydown', function (e) {
        var to = g.tabs[e.key === 'ArrowRight' ? i + 1 : e.key === 'ArrowLeft' ? i - 1 : -1];
        if (to) { playGuide(g, to.dataset.tab); to.focus(); }
      });
    });
    root.querySelectorAll('.guide-steps button').forEach(function (b) {
      b.addEventListener('click', function () { stopGuide(g); showGuideStep(g, Number(b.dataset.step)); });
    });
    return g;
  }
  function guideSteps(g) { return g.root.querySelectorAll('[data-panel="' + g.tab + '"] .guide-steps button'); }
  function showGuideStep(g, n) {
    g.step = n;
    g.root.querySelector('[data-panel="' + g.tab + '"] .guide-stage').dataset.step = String(n);
    guideSteps(g).forEach(function (b) {
      if (Number(b.dataset.step) === n) { b.setAttribute('aria-current', 'step'); } else { b.removeAttribute('aria-current'); }
    });
  }
  function stopGuide(g) { clearInterval(g.timer); g.timer = null; }
  // From the first step of a tab. Tabs never change by themselves.
  function playGuide(g, tab) {
    stopGuide(g);
    g.tab = tab;
    g.tabs.forEach(function (t) {
      var on = t.dataset.tab === tab;
      t.setAttribute('aria-selected', String(on));
      t.tabIndex = on ? 0 : -1;
    });
    // Both tabs keep their place, so the window does not change its size.
    g.root.querySelectorAll('[data-panel]').forEach(function (p) { p.classList.toggle('is-off', p.dataset.panel !== tab); });
    showGuideStep(g, 1);
    if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      g.timer = setInterval(function () { showGuideStep(g, g.step % guideSteps(g).length + 1); }, GUIDE_STEP_MS);
    }
  }
  function openGuide(e) {
    guideOpener = e.currentTarget;
    stopGuide(mainGuide);
    $('guideShow').checked = state.showGuide;
    showModal('learnDlg');
    playGuide(dialogGuide, guideOpener.dataset.guide || 'quick');
  }
  function closeGuide() { hideModal('learnDlg'); }
  function guideClosed() {
    stopGuide(dialogGuide);
    if (!$('teach').hidden) { playGuide(mainGuide, mainGuide.tab); }
    if (guideOpener) { guideOpener.focus(); }
  }
  function renderTeach() {
    var on = state.showGuide && !filesMode() && !state.tl && !state.now && !state.unmatched && !state.off && !state.looking;
    if (on === !$('teach').hidden) { return; }
    $('teach').hidden = !on;
    $('tabs').hidden = $('trackPanel').hidden = on;
    $('listHead').textContent = on ? 'Welcome' : 'Tracklist';
    if (!on) { stopGuide(mainGuide); } else if (!$('learnDlg').open) { playGuide(mainGuide, 'quick'); }
  }
  // Fills in the drawings that exist already, then copies the tutorial to the start screen.
  function buildGuides() {
    var body = $('learnDlg').querySelector('.guide-body');
    body.querySelectorAll('[data-icon]').forEach(function (n) { n.innerHTML = MEDIUM_ICONS[n.dataset.icon]; });
    body.querySelector('.scene-enjoy .cat').innerHTML = body.querySelector('.scene-4 .cat').innerHTML;
    $('teachGuide').appendChild(body.cloneNode(true));
    dialogGuide = makeGuide($('learnDlg'));
    mainGuide = makeGuide($('teach'));
  }
  function setShowGuide(on) {
    state.showGuide = on;
    renderTeach();
    call('set_show_guide', on).then(report);
  }

  /* ---------- Settings modal ---------- */
  // prints: where the learned albums are, as {folder, default_folder, picked, available}. chosen: not saved yet;
  // '' is the default folder, null means unchanged.
  var prints = null;
  var printsChosen = null;
  function renderPrintsFolder() {
    if (!prints) { return; }
    var busy = state.status !== 'idle';
    var isDefault = printsChosen === null ? !prints.picked : !printsChosen;
    var folder = printsChosen === null ? prints.folder : printsChosen || prints.default_folder;
    $('printsFolder').textContent = $('printsFolder').title = folder;
    $('btnPrintsChoose').disabled = busy;
    $('btnPrintsDefault').disabled = busy || isDefault;
    $('printsNote').textContent = busy ? 'Stop listening to change the folder.'
      : printsChosen !== null ? 'Learned albums move to this folder when you save.'
      : !prints.available ? 'This folder is not available right now. Connect the drive, or choose another folder.'
      : 'Fingerprints of learned albums are kept here. Audio is never saved.';
  }
  function choosePrintsFolder() {
    call('choose_prints_folder').then(function (res) {
      if (res && res.ok === false) { settingsError(res.error); return; }
      if (res && res.folder) { settingsError(''); printsChosen = res.folder; renderPrintsFolder(); }
    });
  }

  var SECRET_FIELDS = { setLfmSecret: 'LASTFM_API_SECRET', setLfmSession: 'LASTFM_SESSION_KEY', setLbToken: 'LISTENBRAINZ_TOKEN', setDiscogsToken: 'DISCOGS_TOKEN' };
  var PLAIN_FIELDS = {
    setSkin: 'UI_SKIN', setLfmUser: 'LASTFM_USERNAME', setLfmKey: 'LASTFM_API_KEY', setDiscogsUser: 'DISCOGS_USERNAME',
    setDiscordId: 'DISCORD_APP_ID', setSample: 'RECORD_SECONDS', setPoll: 'LISTEN_INTERVAL_SEC', setCooldown: 'SCROBBLE_COOLDOWN_SEC'
  };

  function settingsError(msg) {
    var n = $('settingsError');
    n.textContent = msg || '';
    n.hidden = !msg;
  }

  var savedSkin = '';   // A skin shows as soon as it is chosen, and goes back unless it is saved.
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
      savedSkin = $('setSkin').value = document.documentElement.dataset.skin;
      prints = s.prints || null;
      printsChosen = null;
      renderPrintsFolder();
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
    if (printsChosen !== null) { payload.prints_folder = printsChosen; }
    $('settingsSave').disabled = true;   // Moving albums to a slow drive takes a moment.
    call('save_settings', payload).then(function (res) {
      $('settingsSave').disabled = false;
      if (res && res.ok) { savedSkin = payload.values.UI_SKIN; closeSettings(); } else { settingsError(res && res.error || 'Could not save settings'); }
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
    on('btnOpenFolder', 'click', openFolder);
    on('btnPrev', 'click', player.previous);
    on('btnPlay', 'click', playOrPause);
    on('btnNext', 'click', player.next);
    on('seek', 'input', function () { dragging = true; renderPosition(); });
    on('seek', 'change', function () { dragging = false; player.seek(Number($('seek').value)); });
    on('volume', 'input', function () { setVolume(Number($('volume').value)); });
    on('volume', 'change', function () { call('set_volume', Number($('volume').value)); });
    // The space bar plays and pauses, except where it already does something.
    document.addEventListener('keydown', function (e) {
      if (e.key === ' ' && filesMode() && !e.target.closest('button, input, select, a, summary, dialog')) { e.preventDefault(); if (!e.repeat) { playOrPause(); } }
    });
    // Python opens what is dropped, because only it learns where the files are. Without this, the browser would open them.
    window.addEventListener('dragover', draggedOver);
    window.addEventListener('drop', function (e) { e.preventDefault(); });
    on('inputSelect', 'change', function (e) { call('select_input', e.target.value).then(report); });
    on('btnFollow', 'click', followNow);
    on('setSkin', 'change', function (e) { setSkin(e.target.value); });
    on('settingsDlg', 'close', function () { setSkin(savedSkin); });   // also after Esc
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
    on('bpmReadout', 'click', flipBpm);
    on('btnSetList', 'click', function () { call('open_set_list').then(report); });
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
    ['btnTutorial', 'learnHelp', 'pickLearn', 'teachOpen'].forEach(function (id) { on(id, 'click', openGuide); });
    on('learnClose', 'click', closeGuide);
    on('learnDone', 'click', closeGuide);
    on('learnDlg', 'click', function (e) { if (e.target === e.currentTarget) { closeGuide(); } });
    on('learnDlg', 'close', guideClosed);
    on('guideShow', 'change', function (e) { setShowGuide(e.target.checked); });
    on('teachHide', 'click', function () {
      setShowGuide(false);
      logLine('info', 'Tutorial hidden. Click Tutorial at the top to see it again.');
      $('btnTutorial').focus();
    });
    on('btnPrintsChoose', 'click', choosePrintsFolder);
    on('btnPrintsDefault', 'click', function () { printsChosen = prints.picked ? '' : null; renderPrintsFolder(); });
    on('unlockBtn', 'click', unlockRelease);
    on('forgetBtn', 'click', forgetAlbum);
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
    // The tracklist was hidden (see the mini player in styles.css) and lost its place.
    window.matchMedia('(max-height: 619px)').addEventListener('change', function (e) { if (!e.matches) { showCurrentRow(); } });
    if (typeof ResizeObserver === 'function') { new ResizeObserver(resizeCanvases).observe($('wave')); }
  }

  /* ---------- Startup ---------- */
  function hydrate(s) {
    setSkin(s.skin);
    state.showGuide = !!s.show_guide;
    fillInputs(s.inputs || {});
    applyServices(s.services);
    state.coffeeUrl = s.coffee_url || '';
    state.media = s.media || [];
    state.medium = s.medium || '';
    setVolume(Number(s.volume || 100));
    applyFiles({ album: s.files });
    state.scrobbled = {};
    state.locked = state.learned = s.locked || null;
    state.tl = s.tracklist || null;
    renderLock();
    applyFollow(s.follow);
    state.now = s.now || null;
    state.cur = state.now && state.now.track_index >= 0 ? state.now.track_index : -1;
    state.side = activeSide();
    (s.log || []).forEach(function (l) { logLine(l.level || 'info', l.message, l.time); });
    applySync(s.sync || { running: false });
    setMissingCount(s.missing_count);
    renderOff(s.off_collection);
    renderMedium();
    state.status = s.status || 'idle';
    renderFilesMode();
  }

  function start(api) {
    bridge = api;
    call('ready').then(function (s) {
      if (s && s.inputs) { hydrate(s); } else { logLine('bad', 'Backend did not answer'); }
    });
  }

  function init() {
    setSkin();
    player = window.FilePlayer({
      tell: function (kind, i, at, length) { return call('report_playing', kind, i, at, length); },
      tempo: function (r) { if (r && r.ok) { setBpm(r.bpm, r.bpm_flip); } },
      sound: function (data, rate) { call('send_sound', data, rate); },
      changed: playerChanged
    });
    buildGuides();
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
      var learned = 3;
      var fast = false;
      function lockInfo() { return { release_id: 1, artist: tl.artist, title: tl.title, art_url: '', waiting: true, learned: learned, total: tl.tracks.length, available: true }; }
      // Three tracks of silence, long enough to see the player at work.
      var silence = 'data:audio/wav;base64,' + btoa('RIFF\x24\x71\x02\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x40\x1f\x00\x00\x40\x1f\x00\x00\x01\x00\x08\x00data\x00\x71\x02\x00' + new Array(160001).join('\x80'));
      var files = { release_id: 'files:1', artist: 'DJ Meowgaphone', title: 'Nine Lives', year: '2026', sides: ['Album'], tracks: ['Intro: Can Opener', '3 AM Zoomies', 'Knock It Off the Table'].map(function (t, i) { return { i: i, side: 'Album', pos: String(i + 1), title: t }; }) };
      function openFiles() {
        emit({ event: 'files', data: { play: true, album: { id: files.release_id, covers: ['demo-cover.svg'], tracks: files.tracks.map(function (t) { return { url: silence, title: t.title, artist: files.artist, album: files.title, length: 20 }; }) } } });
        emit({ event: 'cleared', data: {} });
        emit({ event: 'tracklist', data: { tracklist: files } });
        return { ok: true, opened: true };
      }
      var samples = 0;   // every second Sample Now shows the "not in Discogs" card
      setInterval(function () { level = status === 'listening' ? -30 + Math.random() * 14 : FLAT_DB; }, 80);
      function svc() { var on = status === 'listening'; return { lastfm: { on: true, text: 'Last.fm: Scrobbling' }, listenbrainz: { on: true, text: 'ListenBrainz: Scrobbling' }, discord: { on: on, text: on ? 'Discord RPC: Active' : 'Discord RPC: Idle' } }; }
      function ok() { return { ok: true }; }
      return {
        ready: function () { return { inputs: { items: [{ id: '2', label: 'Line In (Behringer UCA202)', group: 'Line-In' }, { id: '1', label: 'Microphone Array (Realtek Audio)', group: 'Microphones and other inputs' }, { id: '0', label: 'Windows default input', group: 'Microphones and other inputs' }], selected: '2' }, status: status, media: [{ key: 'vinyl', label: 'Vinyl' }, { key: 'cd', label: 'CD' }, { key: 'cassette', label: 'Cassette' }, { key: 'files', label: 'Files' }], medium: medium, off_collection: null, services: svc(), tracklist: null, now: null, sync: { running: false }, missing_count: 1, skin: '', show_guide: true, log: [{ time: stamp(), level: 'info', message: 'Browser preview: mock backend' }] }; },
        refresh_inputs: function () { return this.ready().inputs; },
        select_input: ok,
        set_medium: function (key) { medium = key; this.stop_listening(); emit({ event: 'medium', data: { medium: key } }); emit({ event: 'cleared', data: {} }); emit({ event: 'tracklist', data: { tracklist: null } }); return ok(); },
        open_music_folder: openFiles,
        report_playing: function (kind, i, at) {
          if (kind === 'started') { emit({ event: 'now', data: { artist: files.artist, track: files.tracks[i].title, album: files.title, year: files.year, format: 'FLAC \u2022 24-bit / 48 kHz', release_id: null, discogs_url: null, art_url: 'demo-cover.svg', source: 'files', track_index: i, side: 'Album' } }); }
          if (at > 10) { emit({ event: 'scrobbled', data: { release_id: files.release_id, track_index: i } }); }
          return { ok: true, bpm: at > 3 ? 128.4 : null, bpm_flip: false };
        },
        send_sound: ok, set_volume: ok,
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
        get_level: function () { return { db: level, signal: status === 'listening' ? 'active' : 'idle', bpm: fast ? 174.2 : 87.1, bpm_flip: true }; },
        flip_bpm: function () { fast = !fast; return { ok: true, bpm: fast ? 174.2 : 87.1, bpm_flip: true }; },
        search_collection: function () { return [{ id: tl.release_id, artist: tl.artist, title: tl.title, year: tl.year, format: 'LP, Album' }]; },
        preview_release: function () { return tl; },
        lock_release: function () { learned = 3; emit({ event: 'tracklist', data: { tracklist: tl } }); emit({ event: 'locked', data: lockInfo() }); return ok(); },
        unlock_release: function () { emit({ event: 'unlocked', data: {} }); return ok(); },
        forget_album: function () { learned = 0; emit({ event: 'learned', data: lockInfo() }); return ok(); },
        set_show_guide: ok,
        choose_prints_folder: function () { return { ok: true, folder: 'D:\\Music\\VinylSpin fingerprints' }; },
        get_missing_records: function () { return [{ key: 'a', artist: 'Radiohead', album: 'OK Computer', track: 'Airbag', first_spun: '' }]; },
        remove_missing_records: function () { return { ok: true, removed: 1, rows: [] }; },
        get_settings: function () { return { values: { RECORD_SECONDS: '12', LISTEN_INTERVAL_SEC: '15', SCROBBLE_COOLDOWN_SEC: '240', DISCORD_APP_ID: '1' }, secrets: { DISCOGS_TOKEN: true }, prints: { folder: 'C:\\Users\\you\\AppData\\Roaming\\VinylSpin\\album_prints', default_folder: 'C:\\Users\\you\\AppData\\Roaming\\VinylSpin\\album_prints', picked: false, available: true } }; },
        save_settings: ok, open_url: ok, open_data_folder: ok, open_lastfm_profile: ok, open_set_list: ok, search_discogs: ok,
        lastfm_begin_auth: ok, lastfm_finish_auth: function () { return { ok: true, session_key: 'mock-session-key' }; }
      };
    }
  };

  init();
})();
