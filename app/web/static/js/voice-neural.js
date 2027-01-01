// The neural voices of the public demo, run in the visitor's browser. The server only sends sound codes, so the page holds
// the agent's audio itself: it is played here and can be written into the recording. Standalone, outside Alpine's state.
(function (g) {
  "use strict";
  var FOLDER = "/voices/";
  var NAMES = { de: "Thorsten", en: "Cori" };
  var runtime = null, sessions = {};

  function script() {
    if (!runtime) runtime = new Promise(function (resolve, reject) {
      var tag = document.createElement("script");
      tag.src = FOLDER + "ort.wasm.min.js";
      tag.onload = function () {
        g.ort.env.wasm.wasmPaths = FOLDER;
        g.ort.env.wasm.numThreads = 1;
        g.ort.env.wasm.proxy = true; // computes in a worker, so the page stays usable
        resolve(g.ort);
      };
      tag.onerror = function () { runtime = null; tag.remove(); reject(new Error("runtime")); };
      document.head.appendChild(tag);
    });
    return runtime;
  }

  async function download(url, progress) {
    var answer = await fetch(url);
    if (!answer.ok) throw new Error("voice");
    var total = Number(answer.headers.get("content-length")) || 63221984, reader = answer.body.getReader(), parts = [], done = 0;
    for (;;) {
      var piece = await reader.read();
      if (piece.done) break;
      parts.push(piece.value); done += piece.value.length;
      if (progress) progress(Math.min(99, Math.round(done / total * 100)));
    }
    return new Uint8Array(await new Blob(parts).arrayBuffer());
  }

  function load(language, progress) {
    if (!sessions[language]) sessions[language] = (async function () {
      var ort = await script();
      return ort.InferenceSession.create(await download(FOLDER + language + ".onnx", progress), { executionProviders: ["wasm"] });
    })().catch(function (e) { delete sessions[language]; throw e; });
    return sessions[language];
  }

  // Every sentence gets the same loudness, without clipping, and starts and ends softly.
  function level(samples, rate) {
    var sum = 0, count = 0, peak = 0.01;
    for (var i = 0; i < samples.length; i++) {
      var size = Math.abs(samples[i]);
      peak = Math.max(peak, size);
      if (size > 0.02) { sum += size * size; count++; }
    }
    var gain = Math.min(0.89 / peak, count ? 0.13 / Math.sqrt(sum / count) : 1), fade = Math.min(Math.round(rate * 0.012), samples.length >> 1);
    for (var j = 0; j < samples.length; j++) samples[j] *= gain;
    for (var k = 0; k < fade; k++) { samples[k] *= k / fade; samples[samples.length - 1 - k] *= k / fade; }
    return samples;
  }

  // One text as sentences. Each is computed when asked for, so the first can play while the next one is being made.
  async function make(language, text) {
    var session = await load(language);
    var answer = await fetch("/voice-sounds", { method: "POST", headers: { "Content-Type": "application/json" }, credentials: "same-origin",
      body: JSON.stringify({ text: text, language: language }) });
    if (!answer.ok) throw new Error("sounds");
    var sounds = await answer.json();
    return { length: sounds.sentences.length, async sentence(i) {
      var ids = sounds.sentences[i];
      var result = await session.run({
        input: new g.ort.Tensor("int64", BigInt64Array.from(ids, function (n) { return BigInt(n); }), [1, ids.length]),
        input_lengths: new g.ort.Tensor("int64", BigInt64Array.from([BigInt(ids.length)]), [1]),
        scales: new g.ort.Tensor("float32", Float32Array.from(sounds.scales), [3])
      });
      return { samples: level(Float32Array.from(result[session.outputNames[0]].data), sounds.rate), rate: sounds.rate };
    } };
  }

  // Plays through the loudspeakers or headphones and, while a recording runs, into it.
  function player() {
    var context = null, mix = null, microphone = null, voiceLevel = null, current = null, turn = 0;
    function open() { // called from a click, otherwise the browser keeps the sound off
      if (!context) context = new (g.AudioContext || g.webkitAudioContext)();
      if (context.state === "suspended") context.resume();
      return context;
    }
    return {
      open: open,
      async speak(language, text, sounding) { // sounding() is called just before the first sound
        this.stop();
        var mine = turn, job = await make(language, text), audio = open();
        var next = job.length ? job.sentence(0) : null;
        for (var i = 0; i < job.length; i++) {
          var part = await next;
          if (mine !== turn) return "cancelled";
          next = i + 1 < job.length ? job.sentence(i + 1) : null;
          if (next) next.catch(function () {}); // reported when it is awaited
          var buffer = audio.createBuffer(1, part.samples.length, part.rate);
          buffer.getChannelData(0).set(part.samples);
          await new Promise(function (resolve) {
            var source = audio.createBufferSource();
            source.buffer = buffer;
            source.connect(audio.destination);
            if (mix) source.connect(voiceLevel);
            source.onended = resolve;
            current = source;
            if (i === 0 && sounding) sounding();
            source.start();
          });
          current = null;
          if (next) await new Promise(function (resolve) { setTimeout(resolve, 180); });
        }
        return mine === turn ? "ok" : "cancelled";
      },
      stop() { turn++; if (current) { try { current.stop(); } catch (e) {} current = null; } },
      // One track that holds the microphone and, from now on, everything speak() plays.
      async mixed() {
        var audio = open();
        microphone = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
        mix = audio.createMediaStreamDestination();
        voiceLevel = audio.createGain();
        voiceLevel.gain.value = 0.85;
        voiceLevel.connect(mix);
        var even = audio.createDynamicsCompressor(); // a quiet or a loud speaker ends up near the agent's level
        even.threshold.value = -28; even.ratio.value = 4;
        audio.createMediaStreamSource(microphone).connect(even);
        var room = audio.createGain(); // headroom, so that talking over the agent does not clip the recording
        room.gain.value = 0.7;
        even.connect(room);
        room.connect(mix);
        return mix.stream;
      },
      unmix() {
        if (microphone) microphone.getTracks().forEach(function (t) { t.stop(); });
        microphone = mix = null;
      }
    };
  }

  g.DemoNeural = { names: NAMES, load: load, player: player, supported: Boolean(g.WebAssembly && (g.AudioContext || g.webkitAudioContext) && g.BigInt64Array) };
})(globalThis);
