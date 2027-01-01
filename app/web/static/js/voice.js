/* The practice call. Records one answer at a time and sends it to this application only; no speech service of the browser is used.
   The public demo has no speech models on its server: the visitor's browser speaks, recognises the answers itself (voice-ears.js,
   no sound leaves the device) and records the call, if the visitor agreed. That recording stays in the browser. */
(function () {
  "use strict";

  var SILENCE_MS = 1000, LONGEST_MS = 30000, SHORTEST_MS = 250, UNHEARD_MS = 7000;
  var SAMPLES = {
    en: "Hi, I’m Bella and Bona’s AI assistant. Would Tuesday at eleven work for a tasting?",
    de: "Hallo, ich bin der KI-Assistent von Bella und Bona. Passt Ihnen Dienstag um elf für eine Verkostung?"
  };

  function request(path, body) {
    return fetch("/api/v1/voice" + path, {
      method: "POST", headers: { "Accept": "application/json", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify(body || {})
    }).catch(function () { throw new Error("The application does not answer. Check that it is running."); }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "This answer could not be processed. Try again.");
        return data;
      });
    });
  }
  function base64(blob) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () { resolve(String(reader.result).split(",")[1] || ""); };
      reader.onerror = function () { reject(new Error("The recording cannot be read.")); };
      reader.readAsDataURL(blob);
    });
  }

  document.addEventListener("alpine:init", function () {
    Alpine.data("voiceCall", function (company, speech, results, statuses) {
      // Not part of the reactive state: Alpine would wrap these browser objects.
      var stream = null, context = null, analyser = null, recorder = null, player = null, timer = null, round = 0, tape = null;
      var kit = window.DemoVoices ? window.DemoVoices.create() : null, unwatch = null, previews = 0, unheard = false;
      var interfaceLanguage = document.documentElement.lang === "de" ? "de" : "en";
      var neural = window.DemoNeural && window.DemoNeural.supported ? window.DemoNeural.player() : null, browserChosen = {}, mixing = false;
      return {
        phase: "ready", language: interfaceLanguage, spoken: interfaceLanguage, voices: [], voice: "", voiceName: "", previewing: false, natural: false, loading: 0, active: false, call: null, turns: [], typed: "", error: "", level: 0, result: null, microphone: false, statuses: statuses, crm: null, summary: "", recording: false,
        canDictate: Boolean(window.DemoEars && window.DemoEars.supported && window.MediaRecorder && navigator.mediaDevices), canRecord: Boolean(window.MediaRecorder && navigator.mediaDevices), dictate: true, manual: false, interim: "", hint: "", heard: "", tested: "", testing: false, busy: false, device: "", restarts: 0, loadingWhat: "Loading the natural voice", taping: false, tapeUrl: "", tapeName: "",

        init: function () { // the browser's voices arrive late in some browsers, so the list is watched
          var self = this;
          if (!kit || !this.$root.hasAttribute("data-browser-speech")) return;
          unwatch = kit.watch(function () { self.refresh(); });
          this.$watch("language", function () { self.stopPreview(); self.refresh(); });
        },
        refresh: function () { // only plain texts go into the reactive state
          var chosen = kit.current(this.language), own = null;
          if (neural) own = window.DemoNeural.names[this.language] + " · " + tr("natural voice, can be recorded");
          this.natural = Boolean(own) && !browserChosen[this.language];
          var name = function (v) { return v.name + " · " + v.lang.replace("_", "-") + " · " + tr(v.localService ? "on this device" : "online"); };
          this.voices = kit.available(this.language).map(function (v) { return { id: kit.id(v), label: name(v) }; });
          this.voice = chosen ? kit.id(chosen) : "";
          this.voiceName = chosen ? name(chosen) : "";
          if (!own) return;
          this.voices.unshift({ id: "natural", label: own });
          if (this.natural) { this.voice = "natural"; this.voiceName = own; }
        },
        pick: function (id) {
          this.stopPreview(); browserChosen[this.language] = id !== "natural";
          if (id !== "natural") kit.select(this.language, id);
          this.refresh();
        },
        prepare: async function (language) { // the voice file is downloaded once and then kept by the browser
          var self = this;
          this.loading = 1; this.loadingWhat = "Loading the natural voice";
          try { await window.DemoNeural.load(language, function (percent) { self.loading = Math.max(1, percent); }); return true; }
          catch (e) {
            browserChosen[language] = true; this.refresh();
            this.error = tr("The natural voice could not be loaded. A browser voice is used, so the agent is not on a recording.");
            return false;
          } finally { this.loading = 0; }
        },
        preview: async function () {
          var mine = ++previews;
          this.error = ""; this.previewing = true;
          var language = this.language, outcome;
          if (this.natural) {
            neural.open();
            if (!await this.prepare(language) || mine !== previews) { this.previewing = false; return; }
            outcome = await neural.speak(language, SAMPLES[language]).catch(function () { return "error"; });
          } else outcome = await kit.speak(language, SAMPLES[language]);
          if (mine !== previews) return;
          this.previewing = false;
          if (outcome !== "ok" && outcome !== "cancelled") this.error = tr("This voice cannot be played. Choose another one, or read and type.");
        },
        stopPreview: function () { previews++; this.previewing = false; if (kit) kit.stop(); if (neural) neural.stop(); },
        label: function () {
          if (this.phase === "ended") return this.result ? tr("The call has ended.") + " " + tr(results[this.result.result] || "") + "." : tr("The call has ended.");
          var said = { ready: "Ready to start.", starting: "Connecting.", speaking: "The agent is speaking.", listening: "Your turn. Speak now.", thinking: "The agent is thinking.",
            typing: "Your turn. Type your answer." }[this.phase]; return tr(said);
        },
        recordable: function () { // here the application records, in the public demo the browser does
          if (speech[this.language]) return Boolean(navigator.mediaDevices);
          return this.$root.hasAttribute("data-browser-speech") && this.canRecord;
        },
        ask: function () { // consent is given before the call starts, so that the first sentence is already on the recording
          if (!this.recordable()) return this.begin(false);
          this.stopPreview();
          if (this.natural && !speech[this.language]) { neural.open(); this.prepare(this.language); }
          if (this.dictate && this.canDictate && !speech[this.language]) window.DemoEars.load().catch(function () {}); // ready sooner; a failure is told at the start
          this.$refs.ask.showModal();
        },
        decide: function (agreed) { this.$refs.ask.close(); this.begin(agreed); },
        begin: async function (consent) {
          this.error = ""; this.turns = []; this.result = this.crm = null; this.summary = ""; this.recording = false; this.phase = "starting";
          this.microphone = false; this.spoken = this.language;
          unheard = false; this.stopPreview(); if (kit && this.$root.hasAttribute("data-browser-speech")) this.refresh();
          this.discard();
          if (this.natural && !speech[this.spoken]) { neural.open(); await this.prepare(this.spoken); }
          if (consent && !speech[this.spoken]) await this.record();
          this.restarts = 0; this.heard = this.interim = this.tested = this.hint = "";
          if (speech[this.spoken] || (this.dictate && this.canDictate && await this.ready())) this.microphone = await this.openMicrophone();
          try {
            var data = await request("/calls", { company_id: company, language: this.spoken, record: speech[this.spoken] ? consent && this.microphone : this.taping });
            this.call = data.id; this.active = true;
            await this.take(data);
          } catch (e) { this.error = e.message; this.phase = "ready"; this.release(); }
        },
        take: async function (data) {
          var self = this, mine = ++round;
          data.turns.forEach(function (t) { self.turns.push({ key: data.id + "-" + t.n, n: t.n, who: t.who, text: t.text }); });
          this.$nextTick(function () { var last = self.$refs.turns && self.$refs.turns.lastElementChild; if (last) last.scrollIntoView({ block: "nearest" }); });
          if (data.recording === false) this.discard(); // declined or withdrawn in the call
          if (data.ended) this.over(data);
          var said = data.turns.filter(function (t) { return t.who === "agent"; });
          if (speech[this.spoken]) for (var i = 0; i < said.length; i++) await this.play(data.id, said[i].n, mine);
          else if (this.$root.hasAttribute("data-browser-speech")) for (var j = 0; j < said.length && mine === round && !unheard; j++) await this.speak(said[j].text, mine);
          if (mine !== round) return;
          if (data.ended) { this.phase = "ended"; this.release(); }
          else if (unheard) this.phase = "typing"; // nothing was read aloud: no microphone starts by itself
          else this.listen();
        },
        play: async function (call, number, mine) {
          var url = null;
          this.phase = "speaking";
          try {
            var answer = await fetch("/api/v1/voice/calls/" + call + "/speech/" + number + ".wav", { credentials: "same-origin" });
            if (!answer.ok) throw new Error();
            url = URL.createObjectURL(await answer.blob());
            if (mine !== round) return;
            await new Promise(function (resolve, reject) {
              player = new Audio(url);
              player.onended = player.onpause = resolve; player.onerror = reject;
              player.play().catch(reject);
            });
          } catch (e) { this.error = tr("The agent cannot be heard. Read its words below."); } finally { if (url) URL.revokeObjectURL(url); player = null; }
        },
        speak: async function (text, mine) { // never waits longer than the sentence can take: some browsers report no end
          this.phase = "speaking";
          var outcome, self = this;
          if (this.natural) outcome = await neural.speak(this.spoken, text, function () { self.roll(); }).catch(function () { return "error"; });
          else { this.roll(); outcome = kit ? await kit.speak(this.spoken, text) : "unavailable"; }
          this.roll(); // the agent could not be heard: the visitor's side is still recorded
          if (mine !== round || outcome === "ok" || outcome === "cancelled") return;
          unheard = true;
          this.error = tr({ unavailable: "No voice for this language can be used on this device. Read the words below and type your answer.",
            timeout: "The voice did not finish. Read the words below and type your answer." }[outcome] || "The voice failed. Read the words below and type your answer.");
        },
        record: async function () { // starts only after the visitor agreed in the dialog
          try {
            // With the natural voice the agent's audio goes into the same track, so it is recorded with headphones too.
            mixing = this.natural;
            var source = mixing ? await neural.mixed() : await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, autoGainControl: true } });
            var self = this, parts = [], current = new MediaRecorder(source);
            current.ondataavailable = function (e) { if (e.data.size) parts.push(e.data); };
            current.onstop = function () {
              if (mixing) neural.unmix(); else source.getTracks().forEach(function (t) { t.stop(); });
              self.taping = false;
              if (current.discard) return;
              self.tapeName = "practice-call" + (current.mimeType.indexOf("mp4") >= 0 ? ".m4a" : ".webm");
              self.tapeUrl = URL.createObjectURL(new Blob(parts, { type: current.mimeType }));
            };
            tape = current; this.taping = true; // runs from the agent's first sentence on, see roll()
          } catch (e) { this.error = tr("The microphone cannot be used, so the call is not recorded."); }
        },
        roll: function () { // not before the first sound, so the recording does not open with the time the voices take to load
          if (tape && !tape.begun) { tape.begun = true; tape.start(); }
        },
        discard: function () {
          if (tape && (tape.state === "recording" || !tape.begun)) { this.roll(); tape.discard = true; tape.stop(); } // stopping releases the microphone
          if (this.tapeUrl) URL.revokeObjectURL(this.tapeUrl);
          tape = null; this.tapeUrl = "";
        },
        // Records one answer. Silence after speech ends it; with push-to-talk only the button does.
        listen: function (manual) {
          if (!this.microphone) { this.phase = "typing"; return; }
          var self = this, parts = [], samples = new Float32Array(analyser.fftSize), floor = 0.01, spoken = 0, quietSince = 0, begun = performance.now(), last = begun, mine = round;
          var own = !speech[this.spoken], early = null; // the words so far, and how much speech they cover
          this.phase = "listening"; this.manual = Boolean(manual); this.interim = ""; this.hint = "";
          if (context.state === "suspended") context.resume();
          try { recorder = new MediaRecorder(stream); recorder.start(400); }
          catch (e) { this.reopen(mine); return; }
          var current = recorder;
          current.ondataavailable = function (e) { if (e.data.size) parts.push(e.data); };
          current.onerror = function () { current.discard = true; self.reopen(mine); };
          current.onstop = function () {
            if (recorder === current) { clearInterval(timer); self.level = 0; }
            if (current.discard || mine !== round || !self.active) return;
            if (!current.wanted) { self.reopen(mine); return; } // stopped by itself: the microphone went away
            self.send(new Blob(parts, { type: current.mimeType }), early && early.complete && early.covers === spoken ? early.words : null);
          };
          var stop = function () { current.wanted = true; current.stop(); };
          current.finish = stop;
          timer = setInterval(function () {
            var now = performance.now(), sum = 0;
            analyser.getFloatTimeDomainData(samples);
            for (var i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
            var loud = Math.sqrt(sum / samples.length), speaking = loud > Math.max(0.012, floor * 3);
            self.level = Math.min(1, loud * 8);
            if (speaking) { spoken += now - last; quietSince = 0; self.hint = ""; } else { floor = Math.min(0.05, floor * 0.95 + loud * 0.05); if (!quietSince) quietSince = now; }
            last = now;
            if (current.state !== "recording") return;
            // At a short pause, and every few seconds of a long answer, the words so far are read and shown. Read at a pause
            // that goes on, they are the answer, so no time is lost.
            if (own && spoken > SHORTEST_MS && !self.busy && parts.length && (!early || early.covers !== spoken || (quietSince && !early.complete)) && (quietSince ? now - quietSince > 300 : spoken - (early ? early.covers : 0) > 2500)) {
              self.busy = true;
              early = { covers: spoken, complete: Boolean(quietSince), words: window.DemoEars.hear(new Blob(parts, { type: current.mimeType }), self.spoken) };
              early.words.then(function (words) { if (mine === round && (self.phase === "listening" || self.phase === "thinking")) self.interim = words; }, function () {}).then(function () { self.busy = false; });
            }
            if (!self.manual && spoken <= SHORTEST_MS && now - begun > UNHEARD_MS) self.hint = tr("No speech is heard. Watch the level bar while you speak, or use push-to-talk.");
            var over = !self.manual && spoken > SHORTEST_MS && quietSince && now - quietSince > SILENCE_MS;
            if (over || (now - begun > LONGEST_MS && (self.manual || spoken > SHORTEST_MS))) stop();
            else if (now - begun > LONGEST_MS) { current.discard = true; current.stop(); self.listen(); }
          }, 60);
        },
        talk: function () { // push-to-talk: the fallback when silence is not recognised
          if (this.phase !== "listening" && this.phase !== "typing") return;
          this.quiet(); this.error = ""; this.listen(true);
        },
        reopen: async function (mine) { // the recording stopped unexpectedly: the microphone is opened again
          clearInterval(timer); this.level = 0;
          if (mine !== round || !this.active) return;
          if (++this.restarts > 3 || !await this.openMicrophone()) {
            this.microphone = false; this.phase = "typing";
            this.error = tr("The microphone stopped working. Check the device, then type or start a new call.");
          } else if (mine === round && this.active) this.listen();
        },
        openMicrophone: async function () {
          try {
            if (stream) stream.getTracks().forEach(function (t) { t.stop(); });
            if (context) context.close();
            stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
            context = new AudioContext();
            await context.resume();
            analyser = context.createAnalyser(); analyser.fftSize = 1024;
            context.createMediaStreamSource(stream).connect(analyser);
            this.device = stream.getAudioTracks()[0].label;
            return true;
          } catch (e) {
            var why = { NotAllowedError: "The browser does not allow the microphone. Allow it at the left of the address bar, then try again.",
              NotFoundError: "No microphone is connected.", NotReadableError: "Another program is using the microphone, or Windows blocks it." }[e && e.name];
            this.error = tr(why || "The microphone cannot be used. Allow it in the browser, or type your answers.");
            return false;
          }
        },
        ready: async function () { // the recogniser is downloaded once and then kept by the browser
          var self = this;
          this.loading = 1; this.loadingWhat = "Loading speech recognition";
          try { await window.DemoEars.load(function (percent) { self.loading = Math.max(1, percent); }); return true; }
          catch (e) { this.error = tr("Speech recognition could not be loaded on this device. Type your answers."); return false; }
          finally { this.loading = 0; }
        },
        testMicrophone: async function () { // before the call: does sound arrive, and is it understood?
          if (this.testing) return;
          this.error = ""; this.tested = ""; this.testing = true;
          try {
            var own = !speech[this.language] && this.canDictate;
            if (own && !await this.ready()) return;
            if (!await this.openMicrophone()) return;
            var self = this, parts = [], peak = 0, samples = new Float32Array(analyser.fftSize), current = new MediaRecorder(stream);
            current.ondataavailable = function (e) { if (e.data.size) parts.push(e.data); };
            var meter = setInterval(function () {
              analyser.getFloatTimeDomainData(samples);
              var loud = Math.sqrt(samples.reduce(function (s, x) { return s + x * x; }, 0) / samples.length);
              peak = Math.max(peak, loud); self.level = Math.min(1, loud * 8);
            }, 60);
            this.tested = tr("Speak now, for five seconds.");
            current.start();
            await new Promise(function (resolve) { setTimeout(resolve, 5000); });
            await new Promise(function (resolve) { current.onstop = resolve; current.stop(); });
            clearInterval(meter); this.level = 0;
            var from = this.device ? " (" + this.device + ")" : "";
            if (peak < 0.012) this.tested = tr("No sound arrives from the microphone. Check which input device is selected.") + from;
            else if (!own) this.tested = tr("The microphone works.") + from;
            else {
              this.tested = tr("Reading what you said.");
              var words = await window.DemoEars.hear(new Blob(parts, { type: current.mimeType }), this.language);
              this.tested = (words ? tr("The microphone works. Heard:") + " “" + words + "”" : tr("Sound arrives, but no words were recognised. Speak closer to the microphone.")) + from;
            }
          } catch (e) { this.tested = ""; this.error = tr("The microphone test failed. Try again."); }
          finally { this.testing = false; this.release(); }
        },
        finishSpeaking: function () { if (recorder && recorder.state === "recording") recorder.finish(); },
        send: async function (blob, early) {
          var mine = round;
          this.phase = "thinking"; this.error = "";
          try {
            if (speech[this.spoken]) return await this.answered({ audio: await base64(blob) });
            var words = await (early || window.DemoEars.hear(blob, this.spoken));
            if (mine !== round || !this.active) return;
            this.interim = ""; this.heard = words;
            if (words) return await this.answered({ text: words });
            this.error = tr("Nothing was understood. Say it again."); this.listen();
          } catch (e) { this.failed(e); }
        },
        type: async function () {
          var text = this.typed.trim();
          if (!text || this.phase === "thinking") return;
          this.quiet(); this.typed = ""; this.phase = "thinking"; this.error = "";
          try { await this.answered({ text: text }); } catch (e) { this.typed = text; this.failed(e); }
        },
        answered: async function (body) {
          var mine = round, data = await request("/calls/" + this.call + "/turns", body);
          if (mine !== round || !this.active) return;
          if (data.silent) { this.error = tr("Nothing was understood. Say it again."); this.listen(); return; }
          await this.take(data);
        },
        failed: function (e) { this.error = e.message; if (this.active) this.listen(); },
        quiet: function () { // stops listening and speaking without ending the call
          round++;
          clearInterval(timer);
          if (recorder && recorder.state === "recording") { recorder.discard = true; recorder.stop(); }
          if (player) player.pause();
          this.stopPreview();
        },
        end: async function () {
          this.quiet(); this.active = false; this.phase = "ended";
          try { this.over(await request("/calls/" + this.call + "/end")); } catch (e) { this.error = e.message; }
          this.release();
        },
        over: async function (data) { // the CRM entry is there at once, recording and summary follow
          var self = this, id = data.id;
          this.result = data.result; this.crm = data.crm; this.active = false;
          if (data.result && ["no_consent", "voicemail"].includes(data.result.result)) this.discard();
          this.refreshPast();
          for (var i = 0; i < 40; i++) {
            await new Promise(function (resolve) { setTimeout(resolve, 1500); });
            if (self.call !== id || self.active) return;
            var now = await fetch("/api/v1/voice/calls/" + id, { credentials: "same-origin" }).then(function (r) { return r.json(); }).catch(function () { return {}; });
            if (now.finished) { self.summary = now.summary; self.recording = now.recording; self.refreshPast(); return; }
          }
        },
        refreshPast: function () { // the list of past calls, without leaving the page
          fetch(location.href, { credentials: "same-origin" }).then(function (r) { return r.ok ? r.text() : ""; }).then(function (html) {
            var fresh = new DOMParser().parseFromString(html, "text/html").getElementById("voice-past"), old = document.getElementById("voice-past");
            if (fresh && old) old.innerHTML = fresh.innerHTML;
          }).catch(function () {});
        },
        due: function () { return this.crm && this.crm.due ? new Date(this.crm.due).toLocaleString(window.bbLocale, { timeZone: "Europe/Berlin", dateStyle: "medium", timeStyle: "short" }) : ""; },
        release: function () { // the microphone light goes off with the call
          clearInterval(timer);
          if (stream) stream.getTracks().forEach(function (t) { t.stop(); });
          if (context) context.close();
          stream = context = analyser = recorder = null; this.microphone = false; this.level = 0;
          if (tape && tape.state === "recording") tape.stop();
          else if (tape && !tape.begun) this.discard(); // the call never started
        },
        destroy: function () { this.quiet(); this.release(); if (unwatch) unwatch(); },
      };
    });
  });
  function openLinkedCall() { // a link from the CRM opens the call it names
    var linked = /^#call-\d+$/.test(location.hash) && document.querySelector(location.hash);
    if (linked) { linked.open = true; linked.scrollIntoView(); }
  }
  document.addEventListener("DOMContentLoaded", openLinkedCall);
  window.addEventListener("hashchange", openLinkedCall);
})();
