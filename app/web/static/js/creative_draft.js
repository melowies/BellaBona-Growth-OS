/* Public demo: draws a new advert on a canvas from the visitor's brief. The server only checks the text. */
(function () {
  "use strict";

  var COLOURS = { ivory: "#FFFAF6", blush: "#FFD5E3", pink: "#FFB9D1", rose: "#FCE8EF", burgundy: "#500D28", raspberry: "#C2185B" };
  var THEMES = {
    blush: { sheet: "blush", on: "burgundy", foot: "ivory", stage: "" }, ivory: { sheet: "ivory", on: "burgundy", foot: "blush", stage: "" },
    pink: { sheet: "pink", on: "burgundy", foot: "ivory", stage: "" }, rose: { sheet: "rose", on: "burgundy", foot: "pink", stage: "" },
    burgundy: { sheet: "burgundy", on: "ivory", foot: "ivory", stage: "pink" }
  };
  var SIZES = { square: [1080, 1080], portrait: [1080, 1350], landscape: [1200, 627], carousel: [1080, 1080], video: [1080, 1350], chat: [1080, 1920] };
  var VIDEO_MS = 6000, START_MS = 20000;

  function font(weight, size, serif) { return weight + " " + Math.round(size) + "px " + (serif ? "Newsreader, Georgia, serif" : "'DM Sans', 'Segoe UI', sans-serif"); }

  /* Breaks into lines and makes the type smaller until the text fits its box. */
  function fit(ctx, text, width, height, size, weight, serif, lead, minimum) {
    var lines, step, fits;
    minimum = typeof minimum === "number" ? minimum : 14;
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
      fits = !wide && lines.length * step <= height;
      if (fits || size <= minimum) break;
      size = Math.max(minimum, size - 2);
    }
    return { lines: lines, step: step, fits: fits };
  }

  function write(ctx, text, x, y, width, height, size, weight, serif, colour, lead, minimum) {
    var set = fit(ctx, text, width, height, size, weight, serif, lead, minimum);
    ctx.fillStyle = colour; ctx.textBaseline = "top";
    set.lines.forEach(function (l, n) { ctx.fillText(l, x, y + n * set.step); });
    return set.fits;
  }

  function picture(svg, stage) {
    return image(svg.replace('<svg class="art"', '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="640"')
      .replace(">", "><style>.stage{fill:" + (stage || "none") + "}</style>"));
  }

  function icon(svg) {
    return image(svg.replace('<svg class="icon"', '<svg xmlns="http://www.w3.org/2000/svg" width="84" height="84"').replace(/currentColor/g, COLOURS.raspberry));
  }

  function image(whole) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.onload = function () { resolve(img); };
      img.onerror = function () { reject(new Error(tr("The drawing could not be loaded."))); };
      img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(whole);
    });
  }

  window.bbCreativeWrite = write;
  window.bbCreativePicture = picture;

  /* Draws the advert with the shared layout engine (creative_layouts.js); the older sheet stays as a fallback. */
  function draw(canvas, data, art, card, moment) {
    var layouts = window.bbCreativeLayouts;
    if (!layouts) return drawLegacy(canvas, data, art, card, moment);
    var w = canvas.width, h = canvas.height;
    var isCard = card !== undefined && card !== null;
    var format = isCard ? "carousel" : (w > h ? "landscape" : (h > w ? "portrait" : "square"));
    var story = data.story || [];
    var brief = {
      angle_title: data.angle_title || "", insight: data.insight || story[0] || data.subline || "",
      scenario: data.scenario || story[1] || data.subline || "", hook: data.hook || story[0] || data.headline || "",
      headline: data.headline || "", supporting_copy: data.subline || "", cta: data.cta || "",
      people: data.people || (data.fiction ? "illustrative" : "none"), image_prompt: ""
    };
    var fact = data.facts && data.facts.length ? (isCard ? data.facts[card] || data.facts[0] : data.facts[0]) : null;
    var basis = { angle: data.angle || "", persona: data.persona || "", language: data.language || "de", fact: fact };
    var result = layouts.draw(canvas.getContext("2d"), {
      w: w, h: h, format: format, cardIndex: isCard ? card : null,
      moment: moment === undefined ? null : moment,
      brief: brief, basis: basis, image: art, cta: data.cta || "",
      layout: layouts.autoFor(brief, basis, format, data.persona || ""),
      persona: data.persona || "", language: data.language || "de",
      disclosure: data.fiction || "",
      strings: { fiction: data.fiction || "Fictional scene", perDish: "", toPrice: "" }
    });
    if (result.ok) return true;
    return drawLegacy(canvas, data, art, card, moment);
  }

  /* The earlier single-sheet drawing, kept for browsers without the layout engine.
     card: which part of the carousel, or undefined for a single picture. moment: 0 to 1 in a video. */
  function drawLegacy(canvas, data, art, card, moment) {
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

  /* The Chat Story, 1080 x 1920, placed like the server's chat_story template. at: seconds since the start.
     pictures: the scene on a pink disc, the drawing in the corner of the end card, and the icons of the facts. */
  function story(canvas, data, pictures, at) {
    var ctx = canvas.getContext("2d"), seconds = data.seconds, gap = seconds * 0.115, end = seconds * 0.55;
    var shown = function (from, long) { return Math.max(0, Math.min(1, (at - from) / long)); };
    function box(x, y, w, h, radius, colour) { ctx.fillStyle = colour; ctx.beginPath(); ctx.roundRect(x, y, w, h, radius); ctx.fill(); }
    function disc(x, y, r, colour) { ctx.fillStyle = colour; ctx.beginPath(); ctx.arc(x, y, r, 0, 2 * Math.PI); ctx.fill(); }
    function line(text, x, y, weight, size, serif, colour, align, baseline) {
      ctx.font = font(weight, size, serif); ctx.fillStyle = colour; ctx.textAlign = align || "left"; ctx.textBaseline = baseline || "top";
      ctx.fillText(text, x, y); ctx.textAlign = "left"; ctx.textBaseline = "top";
    }
    /* Comes in from below, like the animations "pop" and "up". */
    function enter(from, long, rise, grow, cx, cy, paint) {
      var t = shown(from, long);
      if (!t) return;
      var scale = grow + (1 - grow) * t;
      ctx.save(); ctx.globalAlpha = t; ctx.translate(cx, cy + rise * (1 - t)); ctx.scale(scale, scale); ctx.translate(-cx, -cy); paint(); ctx.restore();
    }
    ctx.globalAlpha = 1;
    ctx.fillStyle = COLOURS.burgundy; ctx.fillRect(0, 0, 1080, 1920);
    line("Bella&Bona", 72, 200, 600, 68, true, COLOURS.ivory);
    line(data.chat_title, 72, 292, 400, 32, false, COLOURS.ivory);
    line(data.chat_fiction, 1008, 292, 500, 32, false, COLOURS.ivory, "right");

    var y = 390;
    data.chat.forEach(function (message, n) {
      var me = message.who !== data.chat[0].who;
      var set = fit(ctx, message.text, 680, 200, 52, 400, false, 1.22);
      ctx.font = font(400, parseFloat(ctx.font.match(/(\d+)px/)[1]));
      var wide = Math.max.apply(null, set.lines.map(function (l) { return ctx.measureText(l).width; }));
      ctx.font = font(500, 30);
      var width = Math.max(wide, ctx.measureText(message.who).width) + 80, height = 28 + 42 + set.lines.length * set.step + 34;
      var x = me ? 892 - width : 188, top = y;
      enter(n * gap - 0.35, 0.35, 40, 0.94, x + width / 2, top + height / 2, function () {
        box(x, top, width, height, me ? [44, 44, 10, 44] : [44, 44, 44, 10], me ? COLOURS.pink : COLOURS.ivory);
        var face = me ? 962 : 118;
        disc(face, top + height - 46, 46, me ? COLOURS.raspberry : COLOURS.pink);
        line(message.who.charAt(0), face, top + height - 46, 600, 44, true, me ? COLOURS.ivory : COLOURS.burgundy, "center", "middle");
        line(message.who, x + 40, top + 28, 500, 30, false, COLOURS.raspberry);
        write(ctx, message.text, x + 40, top + 70, 680, 200, 52, 400, false, COLOURS.burgundy, 1.22);
      });
      y += height + 34;
    });
    enter(gap * 3.4, 0.6, 40, 0.94, 540, 1500, function () { ctx.drawImage(pictures.scene, 277.5, 1290, 525, 420); });

    var open = shown(end, 0.5);
    if (!open) return;
    ctx.save(); ctx.beginPath(); ctx.rect(0, 1920 * (1 - open), 1080, 1920 * open); ctx.clip();
    ctx.fillStyle = COLOURS.ivory; ctx.fillRect(0, 0, 1080, 1920);
    ctx.drawImage(pictures.corner, 726, 170, 287.5, 230);
    line("Bella&Bona", 72, 250, 600, 80, true, COLOURS.burgundy);
    enter(end + 0.25, 0.5, 60, 1, 540, 620, function () { write(ctx, data.headline, 72, 400, 936, 440, 118, 500, true, COLOURS.burgundy, 1.02); });
    data.facts.forEach(function (fact, n) {
      var top = 890 + n * (140 + 44);
      enter(end + 0.5 + n * 0.25, 0.45, 60, 1, 540, top + 70, function () {
        disc(138, top + 70, 66, COLOURS.blush);
        ctx.drawImage(pictures.icons[n], 96, top + 28, 84, 84);
        var set = fit(ctx, fact.title, 720, 140, 62, 500, true, 1.1);
        write(ctx, fact.title, 240, top + (140 - set.lines.length * set.step) / 2, 720, 140, 62, 500, true, COLOURS.burgundy, 1.1);
      });
    });
    ctx.font = font(500, 56);
    var button = ctx.measureText(data.cta).width + 160;
    enter(end + 1.4, 0.5, 40, 0.94, 72 + button / 2, 1540, function () {
      box(72, 1470, button, 140, 70, COLOURS.burgundy);
      line(data.cta, 152, 1540, 500, 56, false, "#fff", "left", "middle");
    });
    ctx.restore();
  }

  function videoType() {
    if (!window.MediaRecorder || typeof window.MediaRecorder.isTypeSupported !== "function" ||
        !HTMLCanvasElement.prototype.captureStream) return "";
    return ["video/webm;codecs=vp9", "video/webm", "video/mp4"].filter(function (type) { return MediaRecorder.isTypeSupported(type); })[0] || "";
  }

  /* One recording. It starts when the encoder takes the first frame, and lasts as long as the advert; milliseconds 0 only waits for the start. */
  function take(canvas, milliseconds, paint) {
    return new Promise(function (resolve, reject) {
      var type = videoType(), parts = [], started = null, asked = performance.now();
      var failed = function () { reject(new Error(tr("This browser could not record the video."))); };
      if (!type) { failed(); return; }
      var recorder = new MediaRecorder(canvas.captureStream(25), { mimeType: type, videoBitsPerSecond: 4000000 });
      recorder.ondataavailable = function (e) { if (e.data.size) parts.push(e.data); };
      recorder.onerror = failed;
      recorder.onstart = function () { started = performance.now(); };
      recorder.onstop = function () {
        // Without a single frame the browser still hands over a file, which holds only a header and does not play.
        var blob = new Blob(parts, { type: type.split(";")[0] });
        if (started === null || blob.size < 1024) failed(); else resolve(blob);
      };
      recorder.start();
      // A timer, not the animation frame: frames stop in a hidden tab and the recording would never end.
      (function frame() {
        if (recorder.state !== "recording") return;
        var now = performance.now(), t = started === null || !milliseconds ? 0 : (now - started) / milliseconds;
        if (paint(Math.min(1, t) * milliseconds / 1000) === false) {
          reject(new Error(tr("The advert does not fit the video canvas.")));
          recorder.stop();
          return;
        }
        if (t >= 1.1 || (started !== null && !milliseconds) || (started === null && now - asked > START_MS)) recorder.stop();
        else setTimeout(frame, 40);
      })();
    });
  }

  /* paint(at): one frame, at seconds since the start. It returns false when the advert does not fit.
     The first recording of a page waits several seconds for the encoder, and would show a still picture or nothing
     for that time. So a first one, which is thrown away, wakes the encoder. */
  function record(canvas, milliseconds, paint) {
    return take(canvas, 0, paint).then(function () { return take(canvas, milliseconds, paint); });
  }

  /* For the studio: renderFrame(canvas, progress), progress from 0 to 1. */
  window.bbCreativeRecord = function (canvas, data, art, renderFrame) {
    return record(canvas, VIDEO_MS, function (at) {
      var progress = at * 1000 / VIDEO_MS;
      return renderFrame ? renderFrame(canvas, progress) : draw(canvas, data, art, undefined, progress);
    });
  };
  window.bbCreativeVideoType = videoType;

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
        others: Boolean(seed.others),
        make: function () {
          var self = this, format = this.format;
          this.busy = true; this.error = ""; this.made = "";
          this.clear(); // a refused request must not leave the download of an earlier advert
          // New hooks from a winner: every other hook, each with its own prepared headline, one after the other.
          var hooks = !this.others ? [this.hook] : Array.prototype.map.call(document.getElementById("d-hook").options, function (o) { return o.value; })
            .filter(function (key) { return key !== self.hook; });
          hooks.reduce(function (before, hook) { return before.then(function () { return self.one(hook, format); }); }, Promise.resolve())
            .catch(function (e) { self.error = e.message; }).finally(function () { self.busy = false; });
        },
        one: function (hook, format) {
          var self = this;
          return fetch("/creative-draft", {
            method: "POST", credentials: "same-origin", headers: { "Accept": "application/json", "Content-Type": "application/json" },
            body: JSON.stringify({ persona: this.persona, angle: this.angle, hook: hook, language: this.language, headline: this.others ? "" : this.headline, subline: this.subline })
          }).catch(function () { throw new Error(tr("The application does not answer. Check that it is running.")); }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (data) {
              if (r.ok) return data;
              if (data.problems) throw new Error(tr("This text makes a claim an advert may not make.") + " " + data.problems.map(function (p) { return tr(p); }).join("; "));
              throw new Error(typeof data.detail === "string" ? tr(data.detail) : tr("Something in the form is not valid. Check the numbers."));
            });
          }).then(function (data) {
            var theme = THEMES[data.theme] || THEMES.blush, stage = theme.stage && COLOURS[theme.stage];
            var drawings = format === "chat"
              ? Promise.all([picture(data.art, COLOURS.pink), picture(data.art, stage)].concat(data.icons.map(icon))).then(function (all) {
                return { scene: all[0], corner: all[1], icons: all.slice(2) };
              })
              : picture(data.art, stage);
            return Promise.all([drawings, document.fonts.load("600 40px Newsreader"), document.fonts.load("500 40px Newsreader"),
              document.fonts.load("400 40px 'DM Sans'"), document.fonts.load("500 40px 'DM Sans'")]).then(function (ready) { return self.show(data, ready[0], format, hook); });
          });
        },
        clear: function () {
          var box = this.$refs.results;
          box.querySelectorAll("a[download]").forEach(function (a) { URL.revokeObjectURL(a.href); });
          box.textContent = "";
        },
        show: function (data, art, format, hook) {
          var self = this, box = this.$refs.results, size = SIZES[format], cards = format === "carousel" ? [0, 1, 2] : [undefined];
          var jobs = cards.map(function (card) {
            var figure = document.createElement("figure"), canvas = document.createElement("canvas");
            canvas.width = size[0]; canvas.height = size[1];
            canvas.setAttribute("role", "img"); canvas.setAttribute("aria-label", data.headline);
            figure.appendChild(canvas); box.appendChild(figure);
            var name = "advert-" + (format === "chat" ? "chat-story" : format) + (self.others ? "-" + hook : "") + (card === undefined ? "" : "-" + (card + 1));
            if (format === "video" || format === "chat") {
              var paint = format === "chat" ? function (at) { story(canvas, data, art, at); }
                : function (at) { draw(canvas, data, art, undefined, at * 1000 / VIDEO_MS); };
              return record(canvas, format === "chat" ? data.seconds * 1000 : VIDEO_MS, paint).then(function (blob) {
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
