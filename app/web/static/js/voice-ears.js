// The page's side of the recogniser in voice-ears-worker.js.
(function (g) {
  "use strict";
  var worker = null, waiting = {}, number = 0, watching = null, ready = null;
  var source = document.currentScript.src.replace(/voice-ears\.js.*$/, "voice-ears-worker.js");

  function ask(message) {
    if (!worker) {
      worker = new Worker(source, { type: "module" });
      worker.onmessage = function (e) {
        if (e.data.progress !== undefined) { if (watching) watching(e.data.progress); return; }
        var one = waiting[e.data.id];
        delete waiting[e.data.id];
        if (one) e.data.error ? one.reject(new Error(e.data.error)) : one.resolve(e.data.text || "");
      };
      worker.onerror = function () { // the worker file or the library could not be loaded
        Object.keys(waiting).forEach(function (id) { waiting[id].reject(new Error("worker")); });
        waiting = {}; worker.terminate(); worker = ready = null;
      };
    }
    return new Promise(function (resolve, reject) {
      message.id = ++number;
      waiting[message.id] = { resolve: resolve, reject: reject };
      worker.postMessage(message);
    });
  }

  // A recording of any browser format as the 16 kHz samples the model reads.
  async function samples(blob) {
    var context = new g.OfflineAudioContext(1, 1, 16000);
    return (await context.decodeAudioData(await blob.arrayBuffer())).getChannelData(0).slice(0, 16000 * 30);
  }

  g.DemoEars = {
    supported: Boolean(g.Worker && g.WebAssembly && g.OfflineAudioContext),
    load: function (progress) {
      watching = progress;
      if (!ready) ready = ask({}).catch(function (e) { ready = null; throw e; });
      return ready;
    },
    // The words in a recording, or "" if there are none. Marks such as [Music] are not words.
    hear: async function (blob, language) {
      var text = await ask({ audio: await samples(blob), language: language });
      text = text.replace(/\[[^\]]*\]|\([^)]*\)|\*[^*]*\*/g, " ").replace(/\s+/g, " ").trim();
      return /[\p{L}\p{N}]/u.test(text) ? text : "";
    }
  };
})(globalThis);
