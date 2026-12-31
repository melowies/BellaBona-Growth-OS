/* The practice call. Records one answer at a time and sends it to this application only; no speech service of the browser is used.
   Only the public demo, which has no speech models, lets the browser read the agent aloud. */
(function () {
  "use strict";

  var SILENCE_MS = 1300, LONGEST_MS = 30000, SHORTEST_MS = 250;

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
      var stream = null, context = null, analyser = null, recorder = null, player = null, timer = null, round = 0;
      return {
        phase: "ready", language: "de", spoken: "de", active: false, call: null, turns: [], typed: "", error: "", level: 0, result: null, microphone: false, statuses: statuses, crm: null, summary: "", recording: false,

        label: function () {
          if (this.phase === "ended") return this.result ? tr("The call has ended.") + " " + tr(results[this.result.result] || "") + "." : tr("The call has ended.");
          var said = { ready: "Ready to start.", starting: "Connecting.", speaking: "The agent is speaking.", listening: "Your turn. Speak now.", thinking: "The agent is thinking.",
            typing: "Your turn. Type your answer." }[this.phase]; return tr(said);
        },
        begin: async function () {
          this.error = ""; this.turns = []; this.result = this.crm = null; this.summary = ""; this.recording = false; this.phase = "starting";
          this.microphone = false; this.spoken = this.language;
          if (speech[this.spoken]) {
            try {
              stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
              context = new AudioContext();
              analyser = context.createAnalyser(); analyser.fftSize = 1024;
              context.createMediaStreamSource(stream).connect(analyser);
              this.microphone = true;
            } catch (e) { this.error = tr("The microphone cannot be used. Allow it in the browser, or type your answers."); }
          }
          try {
            var data = await request("/calls", { company_id: company, language: this.spoken });
            this.call = data.id; this.active = true;
            await this.take(data);
          } catch (e) { this.error = e.message; this.phase = "ready"; this.release(); }
        },
        take: async function (data) {
          var self = this, mine = ++round;
          data.turns.forEach(function (t) { self.turns.push({ key: data.id + "-" + t.n, n: t.n, who: t.who, text: t.text }); });
          this.$nextTick(function () { var last = self.$refs.turns && self.$refs.turns.lastElementChild; if (last) last.scrollIntoView({ block: "nearest" }); });
          if (data.ended) this.over(data);
          var said = data.turns.filter(function (t) { return t.who === "agent"; });
          if (speech[this.spoken]) for (var i = 0; i < said.length; i++) await this.play(data.id, said[i].n, mine);
          else if (this.$root.hasAttribute("data-browser-speech") && window.speechSynthesis) for (var j = 0; j < said.length && mine === round; j++) await this.speak(said[j].text);
          if (mine !== round) return;
          if (data.ended) { this.phase = "ended"; this.release(); } else this.listen();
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
        speak: function (text) { // never waits longer than the sentence can take: some browsers report no end
          this.phase = "speaking";
          var words = new SpeechSynthesisUtterance(text);
          words.lang = this.spoken === "en" ? "en-GB" : "de-DE";
          return new Promise(function (resolve) {
            var limit = setTimeout(resolve, 3000 + text.length * 90);
            words.onend = words.onerror = function () { clearTimeout(limit); resolve(); };
            window.speechSynthesis.speak(words);
          });
        },
        listen: function () {
          if (!this.microphone) { this.phase = "typing"; return; }
          var self = this, parts = [], samples = new Float32Array(analyser.fftSize), floor = 0.01, spoken = 0, quietSince = 0, begun = performance.now(), last = begun, mine = round;
          this.phase = "listening";
          recorder = new MediaRecorder(stream);
          var current = recorder;
          current.ondataavailable = function (e) { if (e.data.size) parts.push(e.data); };
          current.onstop = function () {
            clearInterval(timer); self.level = 0;
            if (current.discard || mine !== round || !self.active) return;
            self.send(new Blob(parts, { type: current.mimeType }));
          };
          current.start();
          timer = setInterval(function () {
            var now = performance.now(), sum = 0;
            analyser.getFloatTimeDomainData(samples);
            for (var i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
            var loud = Math.sqrt(sum / samples.length), speaking = loud > Math.max(0.012, floor * 3);
            self.level = Math.min(1, loud * 8);
            if (speaking) { spoken += now - last; quietSince = 0; } else { floor = floor * 0.95 + loud * 0.05; if (!quietSince) quietSince = now; }
            last = now;
            var over = spoken > SHORTEST_MS && quietSince && now - quietSince > SILENCE_MS;
            if ((over || (spoken > SHORTEST_MS && now - begun > LONGEST_MS)) && current.state === "recording") current.stop();
            else if (spoken <= SHORTEST_MS && now - begun > LONGEST_MS) { current.discard = true; current.stop(); self.listen(); }
          }, 60);
        },
        finishSpeaking: function () { if (recorder && recorder.state === "recording") recorder.stop(); },
        send: async function (blob) {
          this.phase = "thinking"; this.error = "";
          try { await this.answered({ audio: await base64(blob) }); } catch (e) { this.failed(e); }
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
          if (this.$root.hasAttribute("data-browser-speech") && window.speechSynthesis) window.speechSynthesis.cancel();
        },
        end: async function () {
          this.quiet(); this.active = false; this.phase = "ended";
          try { this.over(await request("/calls/" + this.call + "/end")); } catch (e) { this.error = e.message; }
          this.release();
        },
        over: async function (data) { // the CRM entry is there at once, recording and summary follow
          var self = this, id = data.id;
          this.result = data.result; this.crm = data.crm; this.active = false;
          for (var i = 0; i < 40; i++) {
            await new Promise(function (resolve) { setTimeout(resolve, 1500); });
            if (self.call !== id || self.active) return;
            var now = await fetch("/api/v1/voice/calls/" + id, { credentials: "same-origin" }).then(function (r) { return r.json(); }).catch(function () { return {}; });
            if (now.finished) { self.summary = now.summary; self.recording = now.recording; return; }
          }
        },
        due: function () { return this.crm && this.crm.due ? new Date(this.crm.due).toLocaleString("en-GB", { timeZone: "Europe/Berlin", dateStyle: "medium", timeStyle: "short" }) : ""; },
        release: function () { // the microphone light goes off with the call
          clearInterval(timer);
          if (stream) stream.getTracks().forEach(function (t) { t.stop(); });
          if (context) context.close();
          stream = context = analyser = recorder = null; this.microphone = false;
        },
        destroy: function () { this.quiet(); this.release(); },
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
