/* Public demo: draws a new advert on a canvas from the visitor's brief. The server only checks the text. */
(function () {
  "use strict";

  var COLOURS = { ivory: "#FFFAF6", blush: "#FFD5E3", pink: "#FFB9D1", rose: "#FCE8EF", burgundy: "#500D28", raspberry: "#C2185B" };
  var THEMES = {
    blush: { sheet: "blush", on: "burgundy", foot: "ivory", stage: "" }, ivory: { sheet: "ivory", on: "burgundy", foot: "blush", stage: "" },
    pink: { sheet: "pink", on: "burgundy", foot: "ivory", stage: "" }, rose: { sheet: "rose", on: "burgundy", foot: "pink", stage: "" },
    burgundy: { sheet: "burgundy", on: "ivory", foot: "ivory", stage: "pink" }
  };
  var SIZES = { square: [1080, 1080], portrait: [1080, 1350], landscape: [1200, 627], carousel: [1080, 1080], video: [1080, 1350] };
  var VIDEO_MS = 6000;

  function font(weight, size, serif) { return weight + " " + Math.round(size) + "px " + (serif ? "Newsreader, Georgia, serif" : "'DM Sans', 'Segoe UI', sans-serif"); }

  /* Breaks into lines and makes the type smaller until the text fits its box. */
  function write(ctx, text, x, y, width, height, size, weight, serif, colour, lead) {
    var lines, step;
    for (;;) {
      ctx.font = font(weight, size, serif);
      lines = [""];
      // An amount and its currency stay on one line.
      text.replace(/ €/g, "\u00a0€").split(/[ \n]+/).forEach(function (word) {
        var line = lines[lines.length - 1], longer = line ? line + " " + word : word;
        if (ctx.measureText(longer).width <= width || !line) lines[lines.length - 1] = longer;
        else lines.push(word);
      });
      step = size * lead;
      var wide = lines.some(function (l) { return ctx.measureText(l).width > width; });
      if ((!wide && lines.length * step <= height) || size <= 14) break;
      size -= 2;
    }
    ctx.fillStyle = colour; ctx.textBaseline = "top";
    lines.forEach(function (l, n) { ctx.fillText(l, x, y + n * step); });
  }

  function picture(svg, stage) {
    var whole = svg.replace('<svg class="art"', '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="640"')
      .replace(">", "><style>.stage{fill:" + (stage || "none") + "}</style>");
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.onload = function () { resolve(img); };
      img.onerror = function () { reject(new Error(tr("The drawing could not be loaded."))); };
      img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(whole);
    });
  }

  /* One sheet. card: which part of the carousel, or undefined for a single picture. moment: 0 to 1 in a video. */
  function draw(canvas, data, art, card, moment) {
    var ctx = canvas.getContext("2d"), w = canvas.width, h = canvas.height, theme = THEMES[data.theme] || THEMES.blush;
    var wide = w > h, tall = h > w, u = Math.min(w, h) / 100, pad = 6.5 * u, on = COLOURS[theme.on];
    var t = moment === undefined ? 1 : moment;
    var show = function (from) { return Math.max(0, Math.min(1, (t - from) / 0.15)); };
    var said = data.facts.filter(function (f) { return data.headline.indexOf(f.title) < 0; })[0] || data.facts[0];
    var fact = card ? data.facts[card] : said, footH = (h > w ? 28 : 24) * u, textW = wide ? w * 0.52 : w - 2 * pad;
    ctx.globalAlpha = 1;
    ctx.fillStyle = COLOURS[theme.sheet]; ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = on; ctx.textBaseline = "top"; ctx.font = font(600, 5.4 * u, true); ctx.fillText("Bella&Bona", pad, pad);
    if (data.fiction) {
      ctx.font = font(500, 2.4 * u); ctx.textAlign = "right"; ctx.fillText(data.fiction, w - pad, pad + 1.6 * u); ctx.textAlign = "left";
    }
    var first = card === undefined || card === 0;
    var bottom = h - footH;
    // The hook is there in the first frame of a video: a feed shows that frame before it plays.
    ctx.globalAlpha = 1;
    if (first) write(ctx, data.headline, pad, 17 * u, textW, (tall || wide ? 25 : 21) * u, 9.6 * u, 500, true, on, 1.05);
    else write(ctx, data.story[card - 1], pad, 17 * u, textW, 36 * u, 7.6 * u, 500, true, on, 1.12);
    ctx.globalAlpha = show(0.2);
    write(ctx, first ? data.subline : "", pad, (tall || wide ? 45 : 40) * u, textW, 10 * u, 3.7 * u, 400, false, on, 1.32);
    ctx.globalAlpha = 1; // the picture is in the first frame too, and grows a little
    var top = (wide ? 14 : tall ? 57 : 51) * u, boxH = bottom - top - 1.5 * u, boxW = wide ? w * 0.4 : w - 2 * pad;
    var scale = Math.min(boxW / 800, boxH / 640) * (0.94 + 0.06 * show(0.35));
    var left = wide ? w - pad - 800 * scale : (w - 800 * scale) / 2;
    ctx.drawImage(art, left, bottom - 640 * scale - u, 800 * scale, 640 * scale);
    ctx.globalAlpha = 1;
    ctx.fillStyle = COLOURS[theme.foot]; ctx.fillRect(0, bottom, w, footH);
    ctx.font = font(500, 3.2 * u);
    var ctaW = ctx.measureText(data.cta).width + 8.8 * u, ctaH = 8.4 * u, ctaX = w - pad - ctaW, ctaY = bottom + (footH - ctaH) / 2;
    ctx.globalAlpha = show(0.55);
    var foot = fact;
    write(ctx, foot.title, pad, bottom + footH * 0.2, ctaX - pad - 3 * u, 6.5 * u, 5 * u, 500, true, COLOURS.raspberry, 1.2);
    write(ctx, foot.text, pad, bottom + footH * 0.2 + 7.4 * u, ctaX - pad - 3 * u, footH * 0.8 - 8.4 * u, 2.9 * u, 400, false, COLOURS.burgundy, 1.35);
    ctx.globalAlpha = show(0.7);
    ctx.fillStyle = COLOURS.burgundy; ctx.beginPath(); ctx.roundRect(ctaX, ctaY, ctaW, ctaH, ctaH / 2); ctx.fill();
    ctx.fillStyle = "#fff"; ctx.textBaseline = "middle"; ctx.font = font(500, 3.2 * u); ctx.fillText(data.cta, ctaX + 4.4 * u, ctaY + ctaH / 2);
    ctx.globalAlpha = 1;
  }

  function videoType() {
    if (!window.MediaRecorder || !HTMLCanvasElement.prototype.captureStream) return "";
    return ["video/webm;codecs=vp9", "video/webm", "video/mp4"].filter(function (type) { return MediaRecorder.isTypeSupported(type); })[0] || "";
  }

  function record(canvas, data, art) {
    return new Promise(function (resolve, reject) {
      var type = videoType(), parts = [], start = null;
      draw(canvas, data, art, undefined, 0);
      var recorder = new MediaRecorder(canvas.captureStream(25), { mimeType: type, videoBitsPerSecond: 4000000 });
      recorder.ondataavailable = function (e) { if (e.data.size) parts.push(e.data); };
      recorder.onerror = function () { reject(new Error(tr("This browser could not record the video."))); };
      recorder.onstop = function () { resolve(new Blob(parts, { type: type.split(";")[0] })); };
      recorder.start();
      // A timer, not the animation frame: frames stop in a hidden tab and the recording would never end.
      (function frame() {
        if (start === null) start = performance.now();
        var t = (performance.now() - start) / VIDEO_MS;
        draw(canvas, data, art, undefined, Math.min(1, t));
        if (t < 1.1) setTimeout(frame, 40); else recorder.stop();
      })();
    });
  }

  function link(blob, name, label) {
    var a = document.createElement("a");
    a.className = "btn"; a.href = URL.createObjectURL(blob); a.download = name; a.textContent = label;
    return a;
  }

  document.addEventListener("alpine:init", function () {
    Alpine.data("creativeDraft", function (seed) {
      seed = seed || {};
      var first = function (id) { var el = document.getElementById(id); return el && el.options.length ? el.options[0].value : ""; };
      return {
        persona: seed.persona || first("d-persona"), angle: seed.angle || first("d-angle"), hook: seed.hook || first("d-hook"), format: "square",
        language: seed.language || (document.documentElement.lang === "de" ? "de" : "en"), headline: "", subline: "",
        busy: false, error: "", made: "", canRecord: Boolean(videoType()), urls: [],
        make: function () {
          var self = this, format = this.format;
          this.busy = true; this.error = ""; this.made = "";
          this.clear(); // a refused request must not leave the download of an earlier advert
          fetch("/creative-draft", {
            method: "POST", credentials: "same-origin", headers: { "Accept": "application/json", "Content-Type": "application/json" },
            body: JSON.stringify({ persona: this.persona, angle: this.angle, hook: this.hook, language: this.language, headline: this.headline, subline: this.subline })
          }).catch(function () { throw new Error(tr("The application does not answer. Check that it is running.")); }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (data) {
              if (r.ok) return data;
              if (data.problems) throw new Error(tr("This text makes a claim an advert may not make.") + " " + data.problems.map(function (p) { return tr(p); }).join("; "));
              throw new Error(typeof data.detail === "string" ? tr(data.detail) : tr("Something in the form is not valid. Check the numbers."));
            });
          }).then(function (data) {
            var theme = THEMES[data.theme] || THEMES.blush;
            return Promise.all([picture(data.art, theme.stage && COLOURS[theme.stage]), document.fonts.load("600 40px Newsreader"), document.fonts.load("500 40px Newsreader"),
              document.fonts.load("400 40px 'DM Sans'"), document.fonts.load("500 40px 'DM Sans'")]).then(function (ready) { return self.show(data, ready[0], format); });
          }).catch(function (e) { self.error = e.message; }).finally(function () { self.busy = false; });
        },
        clear: function () {
          var box = this.$refs.results;
          box.querySelectorAll("a[download]").forEach(function (a) { URL.revokeObjectURL(a.href); });
          box.textContent = "";
        },
        show: function (data, art, format) {
          var self = this, box = this.$refs.results, size = SIZES[format], cards = format === "carousel" ? [0, 1, 2] : [undefined];
          this.clear();
          var jobs = cards.map(function (card) {
            var figure = document.createElement("figure"), canvas = document.createElement("canvas");
            canvas.width = size[0]; canvas.height = size[1];
            canvas.setAttribute("role", "img"); canvas.setAttribute("aria-label", data.headline);
            figure.appendChild(canvas); box.appendChild(figure);
            var name = "advert-" + format + (card === undefined ? "" : "-" + (card + 1));
            if (format === "video") {
              return record(canvas, data, art).then(function (blob) {
                figure.appendChild(link(blob, name + (blob.type === "video/mp4" ? ".mp4" : ".webm"), tr("Download video")));
              });
            }
            draw(canvas, data, art, card);
            return new Promise(function (resolve) {
              canvas.toBlob(function (blob) { figure.appendChild(link(blob, name + ".png", tr("Download picture"))); resolve(); }, "image/png");
            });
          });
          return Promise.all(jobs).then(function () {
            self.made = tr("Drawn in your browser at {time}. Not stored and not published.", { time: new Date(data.made_at).toLocaleTimeString(document.documentElement.lang) });
          });
        }
      };
    });
  });
})();
