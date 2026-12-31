/* ==========================================================================
   Plays music files (the "Files" format). Only the sound: app.js draws the
   buttons, and Python decides what to scrobble from what is told here.
   Two audio elements take turns, so that the next track is ready in time.
   ========================================================================== */
window.FilePlayer = function (host) {
  'use strict';
  // host.tell(kind, index, position, length): what plays now, for Python. A promise, and host.tempo() gets the answer.
  // host.sound(base64, rate): what it sounds like, for the tempo. host.changed(): something to redraw.

  var READY_SEC = 30;      // Load the next track this long before the current one ends.
  var RESTART_SEC = 3;     // "Previous" goes back to the start of a track that has played for longer than this.
  var SOUND_RATE = 22050;  // About what Python wants for the tempo.
  var album = null;        // {id, tracks: [{url, title, artist, album, length}], covers}
  var index = -1;
  var playing = false;
  var finished = false;    // The last track has ended.
  var attempt = 0;         // Counts the starts, so that a slow one cannot win over a later one.
  var failures = 0;        // Tracks in a row that did not play.
  var volume = 1;
  var decks = [makeDeck(), makeDeck()];
  var deck = decks[0];
  var context = null, loudness = null, meter = null, samples = null;
  var queue = Promise.resolve();

  /* ---------- Telling Python, one thing after the other ---------- */
  function tell(kind) {
    var i = index, at = deck.audio.currentTime || 0, length = lengthNow();
    queue = queue.then(function () { return host.tell(kind, i, at, length); }).then(function (r) { if (playing) { host.tempo(r); } });
  }
  function lengthNow() {
    var d = deck.audio.duration;
    return isFinite(d) && d > 0 ? d : album && album.tracks[index] ? album.tracks[index].length : 0;
  }

  /* ---------- The two audio elements ---------- */
  function makeDeck() {
    var me = { audio: new Audio(), index: -1, told: 0 };
    var a = me.audio;
    a.preload = 'auto';
    a.addEventListener('timeupdate', function () {
      if (me !== deck || !playing) { return; }
      if (Date.now() - me.told >= 1000) { me.told = Date.now(); tell('tick'); }
      if (a.duration - a.currentTime < READY_SEC) { prepare(index + 1); }
    });
    a.addEventListener('seeked', function () { if (me === deck && me.index === index && !me.starting) { tell('moved'); host.changed(); } });
    a.addEventListener('ended', function () {
      if (me !== deck) { return; }
      tell('tick');
      if (index + 1 < album.tracks.length) { playAt(index + 1); return; }
      playing = false;
      finished = true;
      tell('paused');
      host.changed();
    });
    a.addEventListener('error', function () {
      if (me.index < 0) { return; }        // unloaded on purpose
      if (me !== deck) { me.index = -1; return; }   // it gets its chance, and its message, when it is its turn
      failed();
    });
    return me;
  }
  function failed() {
    attempt += 1;
    tell('failed');
    deck.index = -1;
    failures += 1;
    if (failures < album.tracks.length && index + 1 < album.tracks.length) { playAt(index + 1); return; }
    playing = false;
    host.changed();
  }
  function unload(d) {
    d.index = -1;
    d.audio.pause();
    d.audio.removeAttribute('src');
    d.audio.load();
  }
  function prepare(i) {
    var other = decks[deck === decks[0] ? 1 : 0];
    if (!album.tracks[i] || other.index === i) { return; }
    other.index = i;
    other.audio.src = album.tracks[i].url;
  }

  /* ---------- Wave, tempo, and volume ---------- */
  // Averages neighbouring samples down to about 22 kHz mono, and hands over half a second at a time.
  var TAP = 'registerProcessor("tap", class extends AudioWorkletProcessor {' +
    'constructor() { super(); this.every = Math.max(1, Math.round(sampleRate / ' + SOUND_RATE + ')); this.out = new Int16Array(' + SOUND_RATE / 2 + '); this.n = this.k = this.sum = 0; }' +
    'process(inputs) { const ch = inputs[0]; if (!ch.length) { return true; }' +
    'for (let i = 0; i < ch[0].length; i++) { let v = 0; for (const c of ch) { v += c[i]; } this.sum += v / ch.length;' +
    'if (++this.k === this.every) { this.out[this.n++] = Math.max(-1, Math.min(1, this.sum / this.k)) * 32767; this.k = this.sum = 0;' +
    'if (this.n === this.out.length) { this.port.postMessage(this.out.slice()); this.n = 0; } } } return true; } });';

  function connect() {
    if (context) { return; }
    try {
      context = new AudioContext({ latencyHint: 'playback' });
      var tap = context.createGain();
      decks.forEach(function (d) { context.createMediaElementSource(d.audio).connect(tap); });
      loudness = context.createGain();
      tap.connect(loudness);
      loudness.connect(context.destination);
      meter = context.createAnalyser();
      meter.fftSize = 4096;
      samples = new Float32Array(meter.fftSize);
      tap.connect(meter);
      context.audioWorklet.addModule(URL.createObjectURL(new Blob([TAP], { type: 'text/javascript' }))).then(function () {
        var node = new AudioWorkletNode(context, 'tap', { numberOfOutputs: 0 });
        var rate = context.sampleRate / Math.max(1, Math.round(context.sampleRate / SOUND_RATE));
        node.port.onmessage = function (e) { if (playing) { host.sound(base64(e.data), rate); } };
        tap.connect(node);
      }).catch(function () {});   // no tempo then; everything else works
    } catch (e) {
      context = context || {};    // The elements still play by themselves, without wave and tempo.
    }
    setVolume(volume);
  }
  function base64(numbers) {
    var bytes = new Uint8Array(numbers.buffer), text = '';
    for (var i = 0; i < bytes.length; i += 8192) { text += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192)); }
    return btoa(text);
  }
  // dBFS, before the volume: a quiet setting does not flatten the wave.
  function level() {
    if (!meter || !playing) { return -120; }
    meter.getFloatTimeDomainData(samples);
    for (var i = 0, sum = 0; i < samples.length; i++) { sum += samples[i] * samples[i]; }
    return sum > 0 ? Math.max(-120, 10 * Math.log10(sum / samples.length)) : -120;
  }
  function setVolume(v) {
    volume = v;
    var amount = v * v;   // Closer to how loud it sounds.
    if (loudness) { loudness.gain.value = amount; }
    decks.forEach(function (d) { d.audio.volume = loudness ? 1 : amount; });
  }

  /* ---------- Playing ---------- */
  function playAt(i) {
    if (!album || !album.tracks[i]) { return; }
    var mine = attempt += 1;
    var other = decks[deck === decks[0] ? 1 : 0];
    connect();
    if (context.resume) { context.resume(); }
    deck.audio.pause();
    if (other.index === i) { deck = other; }
    deck.starting = true;
    if (deck.index !== i) { deck.index = i; deck.audio.src = album.tracks[i].url; }
    else if (deck.audio.currentTime > 0) { deck.audio.currentTime = 0; }
    index = i;
    playing = true;
    finished = false;
    var me = deck;
    me.audio.play().then(function () {
      me.starting = false;
      if (mine !== attempt) { return; }
      failures = 0;
      me.told = Date.now();
      tell('started');
      showOnKeyboard();
    }, function (e) {
      me.starting = false;
      if (mine !== attempt || !e || e.name === 'AbortError') { return; }
      if (e.name === 'NotSupportedError') { return; }   // the error event says it, too
      playing = false;                                  // not allowed without a click in this window
      host.changed();
    });
    host.changed();
  }
  function resume() {
    if (!album || playing) { return; }
    if (finished) { playAt(0); return; }
    if (index < 0 || deck.index !== index) { playAt(Math.max(0, index)); return; }
    var mine = attempt += 1;
    playing = true;
    context.resume && context.resume();
    deck.audio.play().then(function () { if (mine === attempt) { tell('resumed'); } }, function () { if (mine === attempt) { playing = false; host.changed(); } });
    host.changed();
  }
  function pause() {
    if (!playing) { return; }
    attempt += 1;
    playing = false;
    deck.audio.pause();
    tell('paused');
    host.changed();
  }
  function seek(sec) {
    if (deck.index !== index || index < 0) { return; }
    finished = false;
    deck.audio.currentTime = Math.max(0, Math.min(sec, lengthNow() - 0.2));
  }
  function next() { if (album && index + 1 < album.tracks.length) { playAt(index + 1); } }
  function previous() {
    if (!album || index < 0) { return; }
    if (deck.audio.currentTime > RESTART_SEC || index === 0) { playAt(index); } else { playAt(index - 1); }
  }

  /* ---------- Media keys, and the player Windows shows for them ---------- */
  function showOnKeyboard() {
    if (!navigator.mediaSession || !window.MediaMetadata) { return; }
    var t = album.tracks[index], cover = album.covers[0];
    navigator.mediaSession.metadata = new MediaMetadata({
      title: t.title, artist: t.artist, album: t.album, artwork: cover ? [{ src: cover }] : []
    });
    useKeys(true);
  }
  function useKeys(on) {
    var keys = { play: resume, pause: pause, nexttrack: next, previoustrack: previous };
    Object.keys(keys).forEach(function (k) { navigator.mediaSession.setActionHandler(k, on ? keys[k] : null); });
  }

  return {
    // The same album again (the user was listening to a record meanwhile) goes on with the same track.
    load: function (a) {
      if (a && album && a.id === album.id) { return; }
      attempt += 1;
      playing = finished = false;
      decks.forEach(unload);
      album = a;
      index = -1;
      failures = 0;
      host.changed();
    },
    // Another format was chosen. Python knows already, so nothing is told.
    leave: function () {
      attempt += 1;
      playing = false;
      decks.forEach(unload);
      if (navigator.mediaSession) { navigator.mediaSession.metadata = null; useKeys(false); }
      host.changed();
    },
    playAt: playAt, resume: resume, pause: pause, next: next, previous: previous, seek: seek, setVolume: setVolume, level: level,
    state: function () {
      var loaded = deck.index === index && index >= 0;
      return { open: !!album, index: index, playing: playing, position: loaded ? deck.audio.currentTime : 0, length: album ? lengthNow() : 0, count: album ? album.tracks.length : 0 };
    }
  };
};
