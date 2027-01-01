/* Bella&Bona advert layout engine: ten expressive poster families drawn on a canvas.
   Used by the Creative Studio (creative_studio.js) and the older draft form (creative_draft.js).
   Art direction: solid brand colour fields, big expressive type, fresh food photography composed
   as a hero with physical props (torn paper, sticky notes), no full-image dark overlay.
   No network, no storage: every advert is drawn in the visitor's browser from the brief and the image. */
(function () {
  "use strict";

  var FONT_SERIF = "Newsreader, Georgia, 'Times New Roman', serif";
  var FONT_SANS = "'DM Sans', 'Segoe UI', Arial, sans-serif";
  var C = {
    burgundy: "#4A1026", burgundyDeep: "#33091A", cream: "#FFF6EC", ivory: "#FFFBF7",
    softPink: "#F9D7E3", pink: "#F5A9C7", pinkDeep: "#EE8FB4", blush: "#FFC4D7",
    raspberry: "#C2185B", green: "#1E6B4C", greenSoft: "#D8F0E0", mint: "#E3F2E7",
    orange: "#F08A3C", yellow: "#FFD84D", yellowSoft: "#FFE9A8", ink: "#2B1720", white: "#FFFFFF"
  };

  var FAMILIES = [
    { key: "poster", de: "Plakat: Frage & Antwort", en: "Poster: question & answer" },
    { key: "foodhero", de: "Foto-Plakat", en: "Full-bleed photo poster" },
    { key: "billboard", de: "Geteilter Bildschirm", en: "Split billboard" },
    { key: "menu", de: "Preis-Karte", en: "Price docket" },
    { key: "chat", de: "Chat-Geschichte", en: "Chat story" },
    { key: "stickers", de: "Sticker-Collage", en: "Sticker collage" },
    { key: "blocks", de: "Farbflächen", en: "Colour blocks" },
    { key: "cards", de: "Schwebende Karten", en: "Floating cards" },
    { key: "grid", de: "Food-Raster", en: "Food grid" },
    { key: "story", de: "Story-Karussell", en: "Story carousel" }
  ];
  var ORDER = FAMILIES.map(function (item) { return item.key; });

  function clamp(value, low, high) { return Math.min(high, Math.max(low, value)); }
  function font(weight, size, serif, italic) { return (italic ? "italic " : "") + weight + " " + Math.max(1, Math.round(size)) + "px " + (serif ? FONT_SERIF : FONT_SANS); }
  function jitter(seed, index) { var v = Math.sin(seed * 12.9898 + index * 78.233) * 43758.5453; return v - Math.floor(v); }

  function rr(ctx, x, y, w, h, r) {
    var rad = Math.max(0, Math.min(r || 0, w / 2, h / 2));
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.arcTo(x + w, y, x + w, y + h, rad);
    ctx.arcTo(x + w, y + h, x, y + h, rad);
    ctx.arcTo(x, y + h, x, y, rad);
    ctx.arcTo(x, y, x + w, y, rad);
    ctx.closePath();
  }
  function fillRR(ctx, x, y, w, h, r, colour) { ctx.fillStyle = colour; rr(ctx, x, y, w, h, r); ctx.fill(); }
  function shadowOn(ctx, blur, offsetY, colour) {
    ctx.shadowColor = colour || "rgba(38, 8, 20, .25)";
    ctx.shadowBlur = blur; ctx.shadowOffsetY = offsetY; ctx.shadowOffsetX = 0;
  }
  function shadowOff(ctx) { ctx.shadowColor = "transparent"; ctx.shadowBlur = 0; ctx.shadowOffsetY = 0; ctx.shadowOffsetX = 0; }

  /* ---- text ---- */
  function normalise(text) { return String(text || "").replace(/[ \t]+/g, " ").replace(/ €/g, "\u00a0€").replace(/€ /g, "€\u00a0").trim(); }
  function fitText(ctx, text, width, maxHeight, size, weight, serif, lead, minimum) {
    var value = normalise(text);
    var low = typeof minimum === "number" ? minimum : 12;
    var step, lines, wide, fits;
    for (;;) {
      ctx.font = font(weight, size, serif);
      lines = [""];
      value.split(/[ \n]+/).forEach(function (word) {
        if (!word) return;
        var line = lines[lines.length - 1];
        var longer = line ? line + " " + word : word;
        if (ctx.measureText(longer).width <= width || !line) lines[lines.length - 1] = longer;
        else lines.push(word);
      });
      step = size * lead;
      wide = lines.some(function (line) { return ctx.measureText(line).width > width; });
      fits = !wide && lines.length * step <= maxHeight;
      if (fits || size <= low) break;
      size = Math.max(low, size - 2);
    }
    return { lines: lines, step: step, size: size, fits: fits, weight: weight, serif: serif, italic: false };
  }
  function heightOf(set) { return set.lines.length * set.step; }
  function paintLines(ctx, set, x, y, colour, tracking) {
    ctx.font = font(set.weight, set.size, set.serif, set.italic);
    ctx.fillStyle = colour;
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    try { ctx.letterSpacing = tracking ? Math.round(-set.size * 0.018) + "px" : "0px"; } catch (e) {}
    set.lines.forEach(function (line, n) { ctx.fillText(line, x, y + n * set.step); });
    try { ctx.letterSpacing = "0px"; } catch (e) {}
    ctx.textAlign = "left";
  }
  /* Draws a block of text; throws when it cannot fit. Returns the height used. */
  function block(ctx, text, x, y, width, maxHeight, size, weight, serif, colour, lead, minimum, opts) {
    opts = opts || {};
    var set = fitText(ctx, text, width, maxHeight, size, weight, serif, lead || 1.08, minimum);
    set.weight = weight; set.serif = serif; set.italic = Boolean(opts.italic);
    if (!set.fits) throw new Error(opts.error || "The text does not fit this layout.");
    paintLines(ctx, set, x, y, colour || C.ink, opts.tracking);
    return heightOf(set);
  }
  function measureSingle(ctx, text, maxWidth, size, weight, serif, minimum, italic) {
    var low = typeof minimum === "number" ? minimum : 9;
    var value = normalise(text);
    for (;;) {
      ctx.font = font(weight, size, serif, italic);
      if (ctx.measureText(value).width <= maxWidth || size <= low) break;
      size = Math.max(low, size - 1);
    }
    /* Even the smallest size can be too wide for a very long line: cut words instead of overflowing. */
    while (value.length > 1 && ctx.measureText(value + "…").width > maxWidth) {
      value = value.replace(/\s+\S+\s*$/, "");
    }
    if (value !== normalise(text)) value = value.replace(/[,.;:!]?$/, "") + "…";
    return { size: size, width: Math.min(maxWidth, ctx.measureText(value).width), text: value };
  }
  function single(ctx, text, x, y, maxWidth, size, weight, serif, colour, opts) {
    opts = opts || {};
    var set = measureSingle(ctx, text, maxWidth, size, weight, serif, opts.minimum, opts.italic);
    ctx.font = font(weight, set.size, serif, opts.italic);
    ctx.fillStyle = colour;
    ctx.textAlign = opts.align || "left";
    ctx.textBaseline = opts.baseline || "top";
    ctx.fillText(set.text, x, y);
    ctx.textAlign = "left";
    return set.width;
  }
  function firstSentence(text) {
    var value = String(text || "").trim();
    var found = value.match(/^.*?[.!?](?=\s|$)/);
    return (found ? found[0] : value).trim();
  }
  function brand(ctx, x, y, size, main, accent) {
    var parts = ["Bella", "&", "Bona"];
    ctx.font = font(600, size, true);
    ctx.textAlign = "left"; ctx.textBaseline = "top";
    var cursor = x;
    parts.forEach(function (part) {
      ctx.fillStyle = part === "&" ? (accent || C.raspberry) : main;
      ctx.fillText(part, cursor, y);
      cursor += ctx.measureText(part).width;
    });
    return cursor - x;
  }
  function brandTag(ctx, x, y, size, bg, main, accent) {
    ctx.font = font(600, size, true);
    var width = ctx.measureText("Bella").width + ctx.measureText("&").width + ctx.measureText("Bona").width;
    var padX = size * 0.62, padY = size * 0.42;
    fillRR(ctx, x, y, width + padX * 2, size * 1.05 + padY * 2, (size * 1.05 + padY * 2) / 2, bg);
    brand(ctx, x + padX, y + padY, size, main, accent);
    return { w: width + padX * 2, h: size * 1.05 + padY * 2 };
  }
  function ctaSize(ctx, label, size) {
    ctx.font = font(700, size, false);
    var width = ctx.measureText(normalise(label)).width + size * 2.9;
    return { w: width, h: size * 2.2 };
  }
  function ctaPill(ctx, label, x, y, size, bg, fg, opts) {
    opts = opts || {};
    var set = ctaSize(ctx, label, size);
    ctx.save();
    if (opts.shadow) shadowOn(ctx, size * 1.1, size * 0.35, "rgba(38, 8, 20, .3)");
    fillRR(ctx, x, y, set.w, set.h, set.h / 2, bg);
    ctx.restore();
    ctx.font = font(700, size, false);
    ctx.fillStyle = fg;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(normalise(label), x + size * 1.25, y + set.h / 2 + size * 0.05);
    if (opts.arrow) {
      var ax = x + set.w - size * 1.15, ay = y + set.h / 2, s = size * 0.55;
      ctx.strokeStyle = fg; ctx.lineWidth = Math.max(2, size * 0.16); ctx.lineCap = "round"; ctx.lineJoin = "round";
      ctx.beginPath(); ctx.moveTo(ax - s, ay + s * 0.7); ctx.lineTo(ax + s * 0.5, ay - s * 0.7); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(ax + s * 0.5 - s * 0.9, ay - s * 0.7); ctx.lineTo(ax + s * 0.5, ay - s * 0.7); ctx.lineTo(ax + s * 0.5, ay - s * 0.7 + s * 0.9); ctx.stroke();
    }
    ctx.textAlign = "left"; ctx.textBaseline = "top";
    return set;
  }

  /* ---- image ---- */
  function cover(ctx, image, x, y, w, h, opts) {
    opts = opts || {};
    if (!image || !image.width || !image.height) throw new Error("The image is missing.");
    var zoom = opts.zoom || 1;
    var scale = Math.max(w / image.width, h / image.height) * zoom;
    var sw = w / scale, sh = h / scale;
    var fx = opts.focusX === undefined ? 0.5 : opts.focusX;
    var fy = opts.focusY === undefined ? 0.5 : opts.focusY;
    var sx = clamp((image.width - sw) * fx, 0, Math.max(0, image.width - sw));
    var sy = clamp((image.height - sh) * fy, 0, Math.max(0, image.height - sh));
    ctx.save();
    if (opts.radius) { rr(ctx, x, y, w, h, opts.radius); ctx.clip(); } else { ctx.beginPath(); ctx.rect(x, y, w, h); ctx.clip(); }
    ctx.drawImage(image, sx, sy, sw, sh, x, y, w, h);
    ctx.restore();
  }
  function circleImage(ctx, image, cx, cy, r, zoom, ring, ringColour) {
    ctx.save();
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.clip();
    var scale = Math.max((2 * r) / image.width, (2 * r) / image.height) * (zoom || 1);
    var sw = (2 * r) / scale, sh = (2 * r) / scale;
    ctx.drawImage(image, (image.width - sw) / 2, (image.height - sh) / 2, sw, sh, cx - r, cy - r, 2 * r, 2 * r);
    ctx.restore();
    if (ring) { ctx.strokeStyle = ringColour || C.cream; ctx.lineWidth = ring; ctx.beginPath(); ctx.arc(cx, cy, r + ring / 2, 0, Math.PI * 2); ctx.stroke(); }
  }
  function archImage(ctx, image, x, y, w, h, opts) {
    opts = opts || {};
    var radius = opts.radius === undefined ? w / 2 : opts.radius;
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(x, y + h);
    ctx.lineTo(x, y + radius);
    ctx.arcTo(x, y, x + radius, y, radius);
    ctx.arcTo(x + w, y, x + w, y + radius, radius);
    ctx.lineTo(x + w, y + h);
    ctx.closePath();
    ctx.clip();
    var zoom = opts.zoom || 1.02;
    var scale = Math.max(w / image.width, h / image.height) * zoom;
    var sw = w / scale, sh = h / scale;
    ctx.drawImage(image, (image.width - sw) / 2, (image.height - sh) / 2, sw, sh, x, y, w, h);
    ctx.restore();
  }

  /* ---- props and decorations ---- */
  function dots(ctx, cx, y, count, active, onColour, offColour) {
    var gap = 16;
    for (var i = 0; i < count; i += 1) {
      ctx.fillStyle = i === active ? onColour : offColour;
      ctx.beginPath(); ctx.arc(cx + (i - (count - 1) / 2) * gap, y, i === active ? 6 : 4.4, 0, Math.PI * 2); ctx.fill();
    }
  }
  function sparkle(ctx, cx, cy, r, colour) {
    ctx.fillStyle = colour;
    ctx.beginPath();
    for (var i = 0; i < 8; i += 1) {
      var rad = i % 2 === 0 ? r : r * 0.3;
      var a = (Math.PI / 4) * i - Math.PI / 2;
      var px = cx + Math.cos(a) * rad, py = cy + Math.sin(a) * rad;
      if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    }
    ctx.closePath(); ctx.fill();
  }
  function squiggle(ctx, x, y, w, amplitude, colour, lineWidth) {
    ctx.strokeStyle = colour; ctx.lineWidth = lineWidth; ctx.lineCap = "round"; ctx.lineJoin = "round";
    ctx.beginPath();
    var steps = 8;
    for (var i = 0; i <= steps; i += 1) {
      var px = x + (w * i) / steps;
      var py = y + (i % 2 === 0 ? 0 : amplitude);
      if (i === 0) ctx.moveTo(px, py); else ctx.quadraticCurveTo(px - w / steps / 2, py, px, py);
    }
    ctx.stroke();
  }
  /* A torn strip of paper with jagged long edges. Draws rotated; content should be drawn in the same transform. */
  function tornStrip(ctx, x, y, w, h, colour, angle, seed) {
    var jag = Math.max(2, h * 0.14);
    ctx.save();
    ctx.translate(x + w / 2, y + h / 2);
    ctx.rotate(angle || 0);
    ctx.translate(-w / 2, -h / 2);
    shadowOn(ctx, 18, 8, "rgba(40, 10, 24, .22)");
    ctx.beginPath();
    ctx.moveTo(0, jag * 0.6);
    for (var i = 1; i <= 12; i += 1) ctx.lineTo((w * i) / 12, jag * (0.25 + jitter(seed || 7, i) * 0.8));
    ctx.lineTo(w, h - jag * (0.25 + jitter((seed || 7) + 3, 5) * 0.8));
    for (var j = 11; j >= 0; j -= 1) ctx.lineTo((w * j) / 12, h - jag * (0.25 + jitter((seed || 7) + 11, j) * 0.8));
    ctx.lineTo(0, jag * (0.25 + jitter((seed || 7) + 23, 2) * 0.8));
    ctx.closePath();
    ctx.fillStyle = colour;
    ctx.fill();
    ctx.restore();
    shadowOff(ctx);
  }
  /* A sticky note with hand-counted tally marks, like the reference prop. */
  function stickyNote(ctx, x, y, size, angle, marks, colour) {
    ctx.save();
    ctx.translate(x + size / 2, y + size / 2);
    ctx.rotate(angle || 0);
    ctx.translate(-size / 2, -size / 2);
    shadowOn(ctx, 16, 8, "rgba(40, 10, 24, .2)");
    fillRR(ctx, 0, 0, size, size, size * 0.06, colour || C.yellow);
    ctx.restore();
    shadowOff(ctx);
    // folded corner
    ctx.save();
    ctx.translate(x + size / 2, y + size / 2);
    ctx.rotate(angle || 0);
    ctx.translate(-size / 2, -size / 2);
    ctx.fillStyle = "rgba(40, 10, 24, .12)";
    ctx.beginPath();
    ctx.moveTo(size, 0); ctx.lineTo(size - size * 0.22, 0); ctx.lineTo(size, size * 0.22); ctx.closePath(); ctx.fill();
    if (marks) {
      ctx.strokeStyle = "rgba(43, 23, 32, .8)";
      ctx.lineWidth = Math.max(1.5, size * 0.035);
      ctx.lineCap = "round";
      var groups = 3, gw = size * 0.2, gapX = size * 0.28, baseY = size * 0.38, lineH = size * 0.09;
      for (var g = 0; g < groups; g += 1) {
        var gx = size * 0.16 + g * gapX;
        for (var s = 0; s < 4; s += 1) {
          ctx.beginPath();
          ctx.moveTo(gx + s * size * 0.045, baseY + g * lineH * 2.6);
          ctx.lineTo(gx + s * size * 0.045, baseY + lineH * 1.6 + g * lineH * 2.6);
          ctx.stroke();
        }
        ctx.beginPath();
        ctx.moveTo(gx - size * 0.02, baseY + lineH * 0.8 + g * lineH * 2.6);
        ctx.lineTo(gx + size * 0.16, baseY + lineH * 1.4 + g * lineH * 2.6);
        ctx.stroke();
      }
    }
    ctx.restore();
  }
  function tape(ctx, x, y, w, h, angle) {
    ctx.save();
    ctx.translate(x + w / 2, y + h / 2);
    ctx.rotate(angle || 0);
    ctx.translate(-w / 2, -h / 2);
    ctx.fillStyle = "rgba(255, 251, 244, .55)";
    rr(ctx, 0, 0, w, h, Math.min(4, h / 2));
    ctx.fill();
    ctx.restore();
  }
  /* A receipt/docket card with a zigzag torn bottom edge. */
  function docket(ctx, x, y, w, h, colour, angle, seed) {
    var teeth = 9, tw = w / teeth, depth = Math.max(3, h * 0.035);
    ctx.save();
    ctx.translate(x + w / 2, y + h / 2);
    ctx.rotate(angle || 0);
    ctx.translate(-w / 2, -h / 2);
    shadowOn(ctx, 20, 9, "rgba(40, 10, 24, .2)");
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(w, 0);
    ctx.lineTo(w, h - depth);
    for (var i = 0; i < teeth; i += 1) {
      var dir = i % 2 === 0 ? 1 : -1;
      ctx.lineTo(w - (i + 0.5) * tw, h + dir * depth * 0.2 + (i % 2 === 0 ? 0 : depth));
      ctx.lineTo(w - (i + 1) * tw, h - depth);
    }
    ctx.lineTo(0, h - depth);
    ctx.closePath();
    ctx.fillStyle = colour || C.white;
    ctx.fill();
    ctx.restore();
    shadowOff(ctx);
    // punched hole at the top like a ticket
    ctx.save();
    ctx.translate(x + w / 2, y + h / 2);
    ctx.rotate(angle || 0);
    ctx.translate(-w / 2, -h / 2);
    ctx.fillStyle = "rgba(40, 10, 24, .1)";
    ctx.beginPath(); ctx.arc(w / 2, 0, Math.max(4, h * 0.03), 0, Math.PI * 2); ctx.fill();
    ctx.restore();
  }

  /* ---- price ---- */
  function priceInfo(o) {
    var collected = [];
    function scan(text) {
      if (!text) return;
      var re = /(?:€\s?\d{1,3}[.,]\d{2})|(?:\d{1,3}[.,]\d{2}\s?€)/g, m;
      while ((m = re.exec(text))) {
        var value = m[0].replace(/\s+/g, " ").trim();
        if (collected.indexOf(value) < 0) collected.push(value);
      }
    }
    if (o.basis && o.basis.fact) { scan(o.basis.fact.title); scan(o.basis.fact.text); }
    scan(o.brief.headline); scan(o.brief.supporting_copy); scan(o.brief.hook); scan(o.brief.insight); scan(o.brief.scenario);
    if (!collected.length) return { found: false, first: "", second: "" };
    return { found: true, first: collected[0], second: collected[1] || "" };
  }
  function progress(o) { return typeof o.moment === "number" ? clamp(o.moment, 0, 1) : 1; }
  function o_enter(p, from, span) { return clamp((p - from) / (span || 0.3), 0, 1); }

  /* Palettes per angle, so every angle keeps its own mood. */
  var PALETTES = {
    poster_pink: { bg: C.pink, ink: C.burgundy, strip: C.yellow, soft: "#FFE3EE", chip: C.cream },
    poster_mint: { bg: C.mint, ink: C.burgundy, strip: C.yellow, soft: C.greenSoft, chip: C.cream },
    poster_cream: { bg: C.cream, ink: C.burgundy, strip: C.yellow, soft: C.softPink, chip: C.white },
    poster_blush: { bg: C.softPink, ink: C.burgundy, strip: C.yellow, soft: C.pink, chip: C.white }
  };
  function paletteFor(key) { return PALETTES[key] || PALETTES.poster_pink; }

  /* ================= families ================= */

  /* Poster: question & answer. Huge type on a solid brand field, an accent word on a torn
     paper strip, the dish as a big circle bleeding off the edge, sticky-note prop. */
  function poster(ctx, o, u) {
    var w = o.w, h = o.h, pad = 5.4 * u, pb = pad + Math.max(1.7 * u, 15);
    var p = progress(o);
    var pal = paletteFor(o.palette);
    var seed = 11 + (o.basis.angle ? o.basis.angle.length : 3);
    var hook = normalise(o.brief.hook || "");
    var headline = normalise(o.brief.headline || "");
    var questionish = /\?/.test(hook) || hook.split(" ").length <= 4;
    var bigText = questionish ? hook : headline;
    var stripText = questionish ? headline : (firstSentence(o.brief.insight) || "");
    if (!stripText || stripText.toLowerCase() === bigText.toLowerCase()) stripText = questionish ? headline : hook;
    var support = firstSentence(o.brief.supporting_copy || "");
    if (support.toLowerCase() === stripText.toLowerCase() || support.toLowerCase() === bigText.toLowerCase()) support = "";
    ctx.fillStyle = pal.bg; ctx.fillRect(0, 0, w, h);
    // soft shadow pool for the dish
    ctx.fillStyle = "rgba(74, 16, 38, .12)";
    ctx.beginPath(); ctx.ellipse(w * (o.wide ? 0.82 : 0.76), h * (o.wide ? 0.62 : 0.78), 30 * u, 9 * u, 0, 0, Math.PI * 2); ctx.fill();
    brand(ctx, pad, pad, 4.2 * u, pal.ink, C.raspberry);
    var r = o.wide ? 23 * u : (o.tall ? 28 * u : 25 * u);
    var cx = o.wide ? w * 0.79 : (o.tall ? w * 0.78 : w * 0.8);
    var cy = o.wide ? h * 0.56 : (o.tall ? h * 0.74 : h * 0.76);
    ctx.save(); shadowOn(ctx, 40, 16, "rgba(40, 8, 20, .3)");
    circleImage(ctx, o.image, cx + (1 - p) * 2 * u, cy, r, 1.02 + p * 0.03);
    ctx.restore();
    ctx.strokeStyle = pal.chip; ctx.lineWidth = 1.4 * u;
    ctx.beginPath(); ctx.arc(cx, cy, r + 0.7 * u, 0, Math.PI * 2); ctx.stroke();
    // giant headline
    var textW = o.wide ? w * 0.6 : w - 2 * pad;
    var bigMax = o.wide ? h * 0.5 : (o.tall ? 40 * u : 34 * u);
    var bigStart = o.wide ? 7.6 * u : (o.tall ? 12.6 * u : 11.4 * u);
    var big = fitText(ctx, bigText, textW, bigMax, bigStart, 700, false, 0.98, 6.4 * u);
    big.weight = 700; big.serif = false;
    if (!big.fits) throw new Error("The headline is too long for this format.");
    var by = pad + (o.wide ? 10 * u : 11.5 * u);
    paintLines(ctx, big, pad, by, pal.ink, true);
    var y = by + heightOf(big) + 1.2 * u;
    // accent word on a torn strip
    if (stripText) {
      var italicSize = Math.min(big.size * 1.35, o.tall ? 12.5 * u : 11 * u);
      var probe = measureSingle(ctx, stripText, w - 2 * pad - 4 * u, italicSize, 600, true, 6 * u, true);
      var stripW = Math.min(w - 2 * pad, probe.width + 7 * u), stripH = probe.size * 1.75;
      var sx = pad, sy = y + 1.4 * u;
      var sIn = o_enter(p, 0.15, 0.3);
      ctx.save();
      ctx.globalAlpha = 0.25 + 0.75 * sIn;
      tornStrip(ctx, sx, sy, stripW, stripH, pal.strip, -0.028 + jitter(seed, 2) * 0.02, seed);
      ctx.restore();
      ctx.save();
      ctx.translate(sx + stripW / 2, sy + stripH / 2);
      ctx.rotate(-0.028 + jitter(seed, 2) * 0.02);
      ctx.font = font(600, probe.size, true, true);
      ctx.fillStyle = pal.ink;
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.fillText(probe.text, 0, probe.size * 0.06);
      ctx.restore();
      ctx.textAlign = "left"; ctx.textBaseline = "top";
      y = sy + stripH + 2.2 * u;
    }
    if (support) block(ctx, support, pad, y, (o.wide ? w * 0.52 : w - 2 * pad - 22 * u), 9 * u, 2.7 * u, 700, false, pal.ink, 1.25, 13);
    // props and CTA
    stickyNote(ctx, pad + 0.4 * u, h - pb - 17.5 * u, 12 * u, -0.09, true);
    var ct = ctaSize(ctx, o.cta, 2.55 * u);
    ctaPill(ctx, o.cta, pad, h - pb - ct.h, 2.55 * u, pal.ink, C.cream, { shadow: true, arrow: true });
  }

  /* Full-bleed photo poster: bright photograph, huge type with a soft text shadow, yellow CTA sticker. */
  function foodhero(ctx, o, u) {
    var w = o.w, h = o.h, pad = 5.2 * u, pb = pad + Math.max(1.7 * u, 15);
    var p = progress(o), support = firstSentence(o.brief.supporting_copy || "");
    cover(ctx, o.image, 0, 0, w, h, { zoom: 1.01 + p * 0.05, focusY: 0.48 });
    brandTag(ctx, pad, pad, 3 * u, C.burgundy, C.cream, C.blush);
    var bigStart = o.wide ? 8 * u : (o.tall ? 12 * u : 10.6 * u);
    var bigMax = o.wide ? h * 0.44 : (o.tall ? 34 * u : 30 * u);
    var big = fitText(ctx, o.brief.headline, w - 2 * pad, bigMax, bigStart, 700, false, 0.98, 6 * u);
    big.weight = 700; big.serif = false;
    if (!big.fits) throw new Error("The headline is too long for this format.");
    var cp = 2.8 * u;
    var sup = support ? fitText(ctx, support, w - 2 * pad - 2 * cp, 8 * u, 2.6 * u, 700, false, 1.28, 13) : null;
    if (sup) { sup.weight = 700; sup.serif = false; if (!sup.fits) sup = null; }
    var supH = sup ? heightOf(sup) : 0;
    var ct = ctaSize(ctx, o.cta, 2.5 * u);
    var contentH = heightOf(big) + (sup ? 1.6 * u + supH : 0) + 2.6 * u + ct.h;
    var by = h - pb - contentH;
    ctx.save();
    shadowOn(ctx, 24, 0, "rgba(30, 6, 16, .5)");
    paintLines(ctx, big, pad, by, C.cream, true);
    ctx.restore();
    var yy = by + heightOf(big);
    if (sup) { paintLines(ctx, sup, pad, yy + 1.6 * u, C.cream); yy += 1.6 * u + supH; }
    ctaPill(ctx, o.cta, pad, yy + 2.6 * u, 2.5 * u, C.yellow, C.burgundy, { shadow: true, arrow: true });
  }

  /* Split billboard: photograph on one side, a deep colour panel with giant type and a torn strip across the seam. */
  function billboard(ctx, o, u) {
    var w = o.w, h = o.h, pad = 5.4 * u, pb = pad + Math.max(1.7 * u, 15);
    var p = progress(o), support = firstSentence(o.brief.supporting_copy || "");
    var pal = paletteFor(o.palette === "poster_mint" ? "poster_mint" : "poster_pink");
    var seed = 17 + (o.basis.angle ? o.basis.angle.length : 5);
    if (o.wide) {
      var seam = Math.round(w * 0.54);
      cover(ctx, o.image, 0, 0, seam, h, { zoom: 1.01 + p * 0.045, focusX: 0.45 });
      ctx.fillStyle = C.burgundy; ctx.fillRect(seam, 0, w - seam, h);
      var px = seam + 4.6 * u, pw = w - seam - 4.6 * u - pad;
      brand(ctx, px, pad, 4 * u, C.cream, C.blush);
      var big = fitText(ctx, o.brief.headline, pw, h * 0.4, 6.6 * u, 700, false, 0.98, 2.6 * u);
      big.weight = 700; big.serif = false;
      if (!big.fits) throw new Error("The headline is too long for this format.");
      paintLines(ctx, big, px, pad + 10 * u, C.cream, true);
      var yy = pad + 10 * u + heightOf(big);
      // accent word across the seam on torn paper
      var accent = normalise(o.brief.hook || "");
      if (accent && accent.toLowerCase() !== normalise(o.brief.headline).toLowerCase()) {
        var probe = measureSingle(ctx, accent, pw + seam - pad, 4.6 * u, 600, true, 2.4 * u, true);
        var stripW = probe.width + 6 * u, stripH = probe.size * 1.8;
        var sx = seam - stripW * 0.42, sy = Math.min(yy + 1.6 * u, h - pb - stripH - 12 * u);
        tornStrip(ctx, sx, sy, stripW, stripH, pal.strip, -0.03, seed);
        ctx.save();
        ctx.translate(sx + stripW / 2, sy + stripH / 2);
        ctx.rotate(-0.03);
        ctx.font = font(600, probe.size, true, true);
        ctx.fillStyle = C.burgundy;
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText(probe.text, 0, probe.size * 0.06);
        ctx.restore();
        ctx.textAlign = "left"; ctx.textBaseline = "top";
        yy = sy + stripH;
      }
      if (support) block(ctx, support, px, yy + 1.8 * u, pw, h * 0.2, 2.2 * u, 500, false, C.softPink, 1.3, 12);
      var ct = ctaSize(ctx, o.cta, 2.25 * u);
      ctaPill(ctx, o.cta, px, h - pb - ct.h, 2.25 * u, C.cream, C.burgundy, { arrow: true });
    } else {
      var imgH = Math.round(h * (o.tall ? 0.4 : 0.42));
      cover(ctx, o.image, 0, 0, w, imgH, { zoom: 1.01 + p * 0.045, focusY: 0.45 });
      brandTag(ctx, pad, pad, 2.9 * u, C.burgundy, C.cream, C.blush);
      fillRR(ctx, -6 * u, imgH - 6 * u, w + 12 * u, h - imgH + 12 * u, 6 * u, C.burgundy);
      ctx.fillStyle = C.burgundy; ctx.fillRect(0, imgH, w, h - imgH);
      var big2 = fitText(ctx, o.brief.headline, w - 2 * pad, o.tall ? 22 * u : 19 * u, o.tall ? 9.4 * u : 8.4 * u, 700, false, 0.98, 3.2 * u);
      big2.weight = 700; big2.serif = false;
      if (!big2.fits) throw new Error("The headline is too long for this format.");
      var top = imgH + 2 * u;
      paintLines(ctx, big2, pad, top, C.cream, true);
      var yy2 = top + heightOf(big2);
      var accent2 = normalise(o.brief.hook || "");
      if (accent2 && accent2.toLowerCase() !== normalise(o.brief.headline).toLowerCase()) {
        var probe2 = measureSingle(ctx, accent2, w - 2 * pad - 6 * u, 6.4 * u, 600, true, 3 * u, true);
        var stripW2 = probe2.width + 6.4 * u, stripH2 = probe2.size * 1.75;
        var sy2 = yy2 + 1.4 * u;
        tornStrip(ctx, pad, sy2, stripW2, stripH2, pal.strip, -0.025, seed + 5);
        ctx.save();
        ctx.translate(pad + stripW2 / 2, sy2 + stripH2 / 2);
        ctx.rotate(-0.025);
        ctx.font = font(600, probe2.size, true, true);
        ctx.fillStyle = C.burgundy;
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText(probe2.text, 0, probe2.size * 0.06);
        ctx.restore();
        ctx.textAlign = "left"; ctx.textBaseline = "top";
        yy2 = sy2 + stripH2;
      }
      if (support) block(ctx, support, pad, yy2 + 1.6 * u, w - 2 * pad - 4 * u, 8 * u, 2.5 * u, 500, false, C.softPink, 1.3, 13);
      var ct2 = ctaSize(ctx, o.cta, 2.5 * u);
      ctaPill(ctx, o.cta, pad, h - pb - ct2.h, 2.5 * u, C.cream, C.burgundy, { arrow: true });
    }
  }

  /* Price docket: a receipt-style card with the price, the dish as a circle, playful but minimal. */
  function menu(ctx, o, u) {
    var w = o.w, h = o.h, pad = 5.4 * u, pb = pad + Math.max(1.7 * u, 15);
    var p = progress(o), sentence = firstSentence(o.brief.supporting_copy || "");
    var price = priceInfo(o);
    var unit = o.strings && o.strings.perDish ? o.strings.perDish : "";
    ctx.fillStyle = C.ivory; ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = C.softPink;
    ctx.beginPath(); ctx.arc(w * 0.09, h * 0.06, 14 * u, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = C.greenSoft;
    ctx.beginPath(); ctx.arc(w * 0.94, h * 0.9, 16 * u, 0, Math.PI * 2); ctx.fill();
    var r = o.wide ? 20 * u : (o.tall ? 24 * u : 22 * u);
    var cx = o.wide ? w * 0.8 : w * 0.76, cy = o.wide ? h * 0.5 : h * 0.34;
    ctx.save(); shadowOn(ctx, 36, 14, "rgba(40, 8, 20, .28)");
    circleImage(ctx, o.image, cx, cy, r, 1.03 + p * 0.03);
    ctx.restore();
    ctx.strokeStyle = C.white; ctx.lineWidth = 1.3 * u;
    ctx.beginPath(); ctx.arc(cx, cy, r + 0.65 * u, 0, Math.PI * 2); ctx.stroke();
    var dw = o.wide ? w * 0.42 : w - 2 * pad;
    var dhMax = o.wide ? h * 0.84 : h - pb - Math.round(h * (o.tall ? 0.42 : 0.44)) - 2 * u;
    var dhMin = o.wide ? h * 0.5 : 40 * u;
    var cp0 = 4 * u;
    var est = cp0 * 0.9 + 7.6 * u + cp0 * 1.4 + 12 * u + (sentence ? 8 * u : 0);
    if (price.found) est += (o.wide ? 12.6 * u : 14 * u) + (price.second ? 4.8 * u : 0) + (unit ? 3.8 * u : 0) + 1 * u;
    var dh = clamp(est, dhMin, dhMax);
    var dx = pad, dy = o.wide ? Math.round((h - dh) / 2) : Math.round(h * (o.tall ? 0.42 : 0.44));
    docket(ctx, dx, dy, dw, dh, C.white, -0.02, 9);
    var cp = 4 * u;
    var ix = dx + cp, iw = dw - 2 * cp;
    var bottom = dy + dh - cp * 0.6;
    brand(ctx, ix, dy + cp * 0.9, 3.4 * u, C.burgundy, C.raspberry);
    var yy = dy + cp * 0.9 + 7.6 * u;
    if (price.found) {
      single(ctx, price.first, ix, yy, iw, o.wide ? 12 * u : 13 * u, 700, false, C.burgundy, { minimum: 40 });
      yy += (o.wide ? 12.6 * u : 14 * u);
      if (price.second) { single(ctx, (o.strings && o.strings.toPrice ? o.strings.toPrice + " " : "") + price.second, ix, yy, iw, 3.8 * u, 700, false, C.green, { minimum: 15 }); yy += 4.8 * u; }
      if (unit) { single(ctx, unit, ix, yy, iw, 2.3 * u, 700, false, C.green, { minimum: 12 }); yy += 3.8 * u; }
      yy += 1 * u;
      var hmax = Math.max(8 * u, (bottom - yy) * 0.55);
      yy += block(ctx, o.brief.headline, ix, yy, iw, hmax, 3.6 * u, 600, true, C.ink, 1.1, 2.2 * u) + 1.2 * u;
    } else {
      var hmax2 = Math.max(10 * u, (bottom - yy) * 0.6);
      yy += block(ctx, o.brief.headline, ix, yy, iw, hmax2, 5.4 * u, 700, false, C.burgundy, 0.98, 2.8 * u) + 1.4 * u;
    }
    if (sentence && bottom - yy > 5 * u) block(ctx, sentence, ix, yy, iw, bottom - yy, 2.2 * u, 500, false, C.ink, 1.3, 12);
    var ct = ctaSize(ctx, o.cta, 2.4 * u);
    ctaPill(ctx, o.cta, pad, h - pb - ct.h, 2.4 * u, C.burgundy, C.cream, { shadow: true, arrow: true });
    tape(ctx, dx + dw * 0.62, dy - 1.2 * u, 7 * u, 2.6 * u, 0.06);
  }

  /* Chat story: a messaging conversation with the dish as a photo message. */
  function chat(ctx, o, u) {
    var w = o.w, h = o.h, pad = 5.4 * u, pb = pad + Math.max(1.7 * u, 15);
    var p = progress(o);
    ctx.fillStyle = "#FFF9F3"; ctx.fillRect(0, 0, w, h);
    brand(ctx, pad, pad * 0.9, 4.2 * u, C.burgundy, C.raspberry);
    if (o.strings && o.strings.fiction) {
      ctx.font = font(700, 1.95 * u, false);
      var fw = ctx.measureText(o.strings.fiction).width + 2.8 * u;
      fillRR(ctx, w - pad - fw, pad * 0.9 + 0.2 * u, fw, 4.2 * u, 2.1 * u, C.greenSoft);
      single(ctx, o.strings.fiction, w - pad - fw + 1.4 * u, pad * 0.9 + 1.55 * u, fw, 1.95 * u, 700, false, C.green);
    }
    var top = pad * 0.9 + 8.6 * u;
    var area = h - pb - top;
    var text1 = o.brief.hook || o.brief.angle_title;
    var text2 = firstSentence(o.brief.supporting_copy);
    var bubbleFont = (o.tall ? 3.3 : 3) * u;
    var bpad = 2.2 * u;
    var leftW = w * 0.7 - pad;
    function bubbleSet(text, width, size) { return fitText(ctx, text, width - 2 * bpad, 100 * u, size, 600, false, 1.24, 12); }
    function bubbleHeight(set) { return 2 * bpad + heightOf(set); }
    var b1 = bubbleSet(text1, leftW, bubbleFont);
    var imgW = Math.min(w * 0.56, 52 * u), imgH = Math.min(imgW * (o.tall ? 0.7 : 0.64), area * 0.32);
    var b2 = text2 ? bubbleSet(text2, w * 0.74 - pad, bubbleFont * 0.92) : null;
    var ctaFont = 2.6 * u;
    var ct = ctaSize(ctx, o.cta, ctaFont);
    var gap = 2 * u;
    var total = function () { return bubbleHeight(b1) + gap + imgH + 1.6 * u + gap + (b2 ? bubbleHeight(b2) + gap : 0) + ct.h; };
    var guard = 0;
    while (total() > area && guard < 8) { imgH *= 0.9; bubbleFont *= 0.95; ctaFont *= 0.96; ct = ctaSize(ctx, o.cta, ctaFont); b1 = bubbleSet(text1, leftW, bubbleFont); if (text2) b2 = bubbleSet(text2, w * 0.74 - pad, bubbleFont * 0.92); gap *= 0.9; guard += 1; }
    if (total() > area) throw new Error("The chat text is too long to fit.");
    var y = top;
    var s1 = o_enter(p, 0.0, 0.12);
    ctx.save(); ctx.globalAlpha = 0.3 + 0.7 * s1;
    shadowOn(ctx, 16, 5, "rgba(60, 20, 40, .12)"); shadowOff(ctx);
    fillRR(ctx, pad, y, leftW, bubbleHeight(b1), 2.8 * u, C.white);
    ctx.restore();
    ctx.save(); ctx.globalAlpha = 0.3 + 0.7 * s1; paintLines(ctx, b1, pad + bpad, y + bpad, C.ink); ctx.restore();
    y += bubbleHeight(b1) + gap;
    var s2 = o_enter(p, 0.15, 0.2);
    ctx.save(); ctx.globalAlpha = 0.3 + 0.7 * s2;
    var ix = w - pad - imgW - 2 * u, iy = y + (1 - s2) * 1.5 * u;
    shadowOn(ctx, 22, 8, "rgba(60, 20, 40, .22)");
    fillRR(ctx, ix - 1.5 * u, iy - 1.5 * u, imgW + 3 * u, imgH + 3 * u, 3 * u, C.greenSoft);
    ctx.restore();
    ctx.save(); ctx.globalAlpha = 0.3 + 0.7 * s2;
    cover(ctx, o.image, ix, iy, imgW, imgH, { radius: 2 * u, zoom: 1.01 + p * 0.035 });
    ctx.restore();
    y += imgH + 3 * u + gap;
    if (b2) {
      var s3 = o_enter(p, 0.4, 0.2);
      ctx.save(); ctx.globalAlpha = 0.3 + 0.7 * s3;
      fillRR(ctx, pad, y, w * 0.74 - pad, bubbleHeight(b2), 2.8 * u, C.white);
      paintLines(ctx, b2, pad + bpad, y + bpad, C.ink);
      ctx.restore();
      y += bubbleHeight(b2) + gap;
    }
    var s4 = o_enter(p, 0.55, 0.25);
    ctx.save(); ctx.globalAlpha = 0.4 + 0.6 * s4;
    ctaPill(ctx, o.cta, w - pad - ct.w, Math.min(y, h - pb - ct.h), ctaFont, C.burgundy, C.cream, { shadow: true, arrow: true });
    ctx.restore();
  }

  /* Sticker collage: the photo as a rotated sticker with word chips, sparkles and squiggles. */
  function stickers(ctx, o, u) {
    var w = o.w, h = o.h, pad = 5.4 * u, pb = pad + Math.max(1.7 * u, 15);
    var p = progress(o), sentence = firstSentence(o.brief.supporting_copy || "");
    var pal = paletteFor(o.palette === "poster_cream" ? "poster_cream" : "poster_pink");
    ctx.fillStyle = pal.bg; ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = pal.chip; ctx.beginPath(); ctx.arc(w * 0.88, h * 0.09, 22 * u, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = C.greenSoft; ctx.beginPath(); ctx.arc(w * 0.06, h * 0.9, 18 * u, 0, Math.PI * 2); ctx.fill();
    sparkle(ctx, w * 0.92, h * 0.4, 3.6 * u, C.orange);
    sparkle(ctx, w * 0.085, h * 0.3, 2.6 * u, C.raspberry);
    squiggle(ctx, pad, h - pb - 1.6 * u, 15 * u, 1.6 * u, C.green, 0.7 * u);
    brand(ctx, pad, pad, 4.2 * u, pal.ink, C.raspberry);
    var bigStart = o.wide ? 7 * u : (o.tall ? 11 * u : 10 * u);
    var bigMax = o.wide ? h * 0.34 : (o.tall ? 30 * u : 26 * u);
    var big = fitText(ctx, o.brief.headline, o.wide ? w * 0.52 : w - 2 * pad, bigMax, bigStart, 700, false, 0.98, 5.6 * u);
    big.weight = 700; big.serif = false;
    if (!big.fits) throw new Error("The headline is too long for this format.");
    paintLines(ctx, big, pad, pad + 9 * u, pal.ink, true);
    var yy = pad + 9 * u + heightOf(big);
    if (sentence) block(ctx, sentence, pad, yy + 1.2 * u, (o.wide ? w * 0.5 : w - 2 * pad - 18 * u), 8 * u, 2.5 * u, 700, false, pal.ink, 1.28, 13);
    // photo sticker
    var fw = o.wide ? w * 0.42 : w * 0.7, fh = o.wide ? h * 0.62 : (o.tall ? 36 * u : 32 * u);
    var fx = o.wide ? w - pad - fw : (w - fw) / 2 + 4 * u;
    var fy = o.wide ? (h - fh) / 2 : Math.max(h * 0.5, yy + 4 * u);
    if (fy + fh > h - pb - 10 * u) fh = Math.max(22 * u, h - pb - 10 * u - fy);
    ctx.save();
    ctx.translate(fx + fw / 2, fy + fh / 2); ctx.rotate(-0.05 + p * 0.008);
    ctx.fillStyle = "rgba(60, 20, 40, .16)"; rr(ctx, -fw / 2 + 1.6 * u, -fh / 2 + 2 * u, fw, fh, 3.2 * u); ctx.fill();
    fillRR(ctx, -fw / 2, -fh / 2, fw, fh, 3.2 * u, C.white);
    ctx.save(); rr(ctx, -fw / 2 + 1.7 * u, -fh / 2 + 1.7 * u, fw - 3.4 * u, fh - 3.4 * u, 2.4 * u); ctx.clip();
    cover(ctx, o.image, -fw / 2 + 1.7 * u, -fh / 2 + 1.7 * u, fw - 3.4 * u, fh - 3.4 * u, { zoom: 1.02 + p * 0.035 });
    ctx.restore(); ctx.restore();
    tape(ctx, fx + fw * 0.68, fy - 1.4 * u, 7 * u, 2.6 * u, -0.08);
    // word chips
    function chip(text, cx, cy, angle, bg, fg) {
      var probe = measureSingle(ctx, text, w * 0.5, 2.3 * u, 700, false, 12);
      var padX = 1.8 * u, ch = probe.size * 1.3 + 2.4 * u;
      ctx.save(); ctx.translate(cx, cy); ctx.rotate(angle);
      ctx.shadowColor = "rgba(40, 10, 24, .2)"; ctx.shadowBlur = 14; ctx.shadowOffsetY = 5;
      fillRR(ctx, -probe.width / 2 - padX, -ch / 2, probe.width + 2 * padX, ch, ch / 2, bg);
      ctx.restore();
      ctx.save(); ctx.translate(cx, cy); ctx.rotate(angle);
      ctx.font = font(700, probe.size, false); ctx.fillStyle = fg;
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.fillText(probe.text, 0, probe.size * 0.05);
      ctx.restore();
      ctx.textAlign = "left"; ctx.textBaseline = "top";
    }
    if (o.brief.hook && normalise(o.brief.hook).toLowerCase() !== normalise(o.brief.headline).toLowerCase()) {
      chip(firstSentence(o.brief.hook), o.wide ? w * 0.26 : w * 0.72, o.wide ? h * 0.16 : h * 0.47, -0.05, C.yellow, C.burgundy);
    }
    if (o.basis.fact && o.basis.fact.title) chip(o.basis.fact.title, o.wide ? w * 0.24 : w * 0.24, o.wide ? h * 0.86 : h * 0.44, 0.04, C.white, C.burgundy);
    var ct = ctaSize(ctx, o.cta, 2.55 * u);
    ctaPill(ctx, o.cta, pad, h - pb - ct.h, 2.55 * u, C.raspberry, C.cream, { shadow: true, arrow: true });
  }

  /* Colour blocks: bold geometric panels, an arch of food, giant type. */
  function blocks(ctx, o, u) {
    var w = o.w, h = o.h, pad = 5.4 * u, pb = pad + Math.max(1.7 * u, 15);
    var p = progress(o), sentence = firstSentence(o.brief.supporting_copy || "");
    var price = priceInfo(o);
    ctx.fillStyle = C.cream; ctx.fillRect(0, 0, w, h);
    if (o.wide) {
      var splitX = Math.round(w * 0.44);
      ctx.fillStyle = C.burgundy; ctx.fillRect(0, 0, splitX, h);
      archImage(ctx, o.image, splitX + 2 * u, 2.4 * u, w - splitX - 2 * u - pad, h - 2.4 * u - pb + 2 * u, { zoom: 1.03 + p * 0.03 });
      ctx.fillStyle = C.green; ctx.fillRect(splitX - 0.9 * u, 0, 1.8 * u, h);
      var px = pad, pw = splitX - pad - 4.5 * u;
      brand(ctx, px, pad, 4 * u, C.cream, C.blush);
      ctx.fillStyle = C.yellow; ctx.beginPath(); ctx.arc(px + 2.4 * u, pad + 9 * u, 2.4 * u, 0, Math.PI * 2); ctx.fill();
      var yy = pad + 13 * u;
      var big = fitText(ctx, o.brief.headline, pw, h * 0.36, 7 * u, 700, false, 0.98, 2.8 * u);
      big.weight = 700; big.serif = false;
      if (!big.fits) throw new Error("The headline is too long for this format.");
      paintLines(ctx, big, px, yy, C.cream, true);
      yy += heightOf(big) + 2 * u;
      if (price.found) {
        single(ctx, price.first, px, yy, pw, 4.6 * u, 700, false, C.yellow, { minimum: 18 });
        yy += 5.6 * u;
        if (price.second) { single(ctx, (o.strings && o.strings.toPrice ? o.strings.toPrice + " " : "") + price.second, px, yy, pw, 2.6 * u, 700, false, C.softPink, { minimum: 12 }); yy += 3.4 * u; }
      }
      if (sentence) block(ctx, sentence, px, yy + 1 * u, pw, h * 0.18, 2.2 * u, 500, false, C.softPink, 1.3, 12);
      var ct = ctaSize(ctx, o.cta, 2.25 * u);
      ctaPill(ctx, o.cta, px, h - pb - ct.h, 2.25 * u, C.cream, C.burgundy, { arrow: true });
    } else {
      var blockH = Math.round(h * (o.tall ? 0.3 : 0.3));
      ctx.fillStyle = C.burgundy; ctx.fillRect(0, 0, w, blockH);
      ctx.fillStyle = C.green; ctx.fillRect(0, blockH, w, 1 * u);
      brand(ctx, pad, pad, 4.3 * u, C.cream, C.blush);
      for (var d = 0; d < 3; d += 1) { ctx.fillStyle = C.yellow; ctx.beginPath(); ctx.arc(w - pad - d * 4.4 * u, pad + 2 * u, 1.1 * u, 0, Math.PI * 2); ctx.fill(); }
      var imgY = blockH - 10 * u, imgH = o.tall ? 34 * u : 31 * u;
      archImage(ctx, o.image, pad + 1.6 * u, imgY, w - 2 * pad - 3.2 * u, imgH, { zoom: 1.03 + p * 0.03 });
      var ty = imgY + imgH + 2.4 * u;
      var big2 = fitText(ctx, o.brief.headline, w - 2 * pad - 6 * u, o.tall ? 17 * u : 15 * u, o.tall ? 7.6 * u : 6.8 * u, 700, false, 0.98, 3 * u);
      big2.weight = 700; big2.serif = false;
      if (!big2.fits) throw new Error("The headline is too long for this format.");
      paintLines(ctx, big2, pad, ty, C.burgundy, true);
      ty += heightOf(big2) + 1.2 * u;
      if (price.found) { single(ctx, price.first, pad, ty, w - 2 * pad, 3.6 * u, 700, false, C.raspberry, { minimum: 14 }); ty += 4.4 * u; }
      if (sentence) block(ctx, sentence, pad, ty + 0.6 * u, w - 2 * pad - 8 * u, 7 * u, 2.35 * u, 500, false, C.ink, 1.3, 12);
      var ct2 = ctaSize(ctx, o.cta, 2.5 * u);
      ctaPill(ctx, o.cta, pad, h - pb - ct2.h, 2.5 * u, C.green, C.cream, { arrow: true });
      ctx.fillStyle = C.yellow; ctx.beginPath(); ctx.arc(w - pad - 4.6 * u, h - pb - ct2.h / 2, 3.2 * u, 0, Math.PI * 2); ctx.fill();
    }
  }

  /* Floating cards: bright lifestyle photo with cream cards. */
  function cards(ctx, o, u) {
    var w = o.w, h = o.h, pad = 5.2 * u, pb = pad + Math.max(1.7 * u, 15);
    var p = progress(o), sentence = firstSentence(o.brief.supporting_copy || "");
    var price = priceInfo(o);
    cover(ctx, o.image, 0, 0, w, h, { zoom: 1.01 + p * 0.05, focusY: 0.48 });
    brandTag(ctx, pad, pad, 3 * u, C.burgundy, C.cream, C.blush);
    var hook = (o.brief.hook || "").trim();
    if (hook && hook.toLowerCase() !== (o.brief.headline || "").trim().toLowerCase()) {
      var hs = measureSingle(ctx, firstSentence(hook), w * 0.42, 2.4 * u, 700, true, 12);
      var chipPadX = 1.8 * u, chipPadY = 1.2 * u, chipW = hs.width + 2 * chipPadX, chipH = hs.size * 1.3 + 2 * chipPadY;
      ctx.save(); shadowOn(ctx, 20, 6, "rgba(24, 6, 14, .26)");
      fillRR(ctx, w - pad - chipW, pad, chipW, chipH, 2 * u, C.yellow);
      ctx.restore();
      ctx.font = font(700, hs.size, true); ctx.fillStyle = C.burgundy; ctx.textBaseline = "top"; ctx.textAlign = "left";
      ctx.fillText(hs.text, w - pad - chipW + chipPadX, pad + chipPadY);
    }
    var cp = 3 * u;
    var cardW = o.wide ? w * 0.46 : w - 2 * pad;
    var bigStart = o.wide ? 5.4 * u : (o.tall ? 7.4 * u : 6.6 * u);
    var hs2 = fitText(ctx, o.brief.headline, cardW - 2 * cp, o.wide ? h * 0.3 : (o.tall ? 20 * u : 17 * u), bigStart, 700, false, 1.0, 2.8 * u);
    hs2.weight = 700; hs2.serif = false;
    if (!hs2.fits) throw new Error("The headline is too long for this format.");
    var headH = heightOf(hs2);
    var sup = sentence ? fitText(ctx, sentence, cardW - 2 * cp, 8 * u, 2.3 * u, 500, false, 1.3, 12) : null;
    if (sup) { sup.weight = 500; sup.serif = false; if (!sup.fits) sup = null; }
    var supH = sup ? heightOf(sup) : 0;
    var ct = ctaSize(ctx, o.cta, 2.4 * u);
    var cardH = cp + headH + (sup ? 1.5 * u + supH : 0) + 2.2 * u + ct.h + cp;
    var enter = 1 - o_enter(p, 0.12, 0.35);
    var cardY = h - pb - cardH + enter * 1.8 * u;
    ctx.save(); shadowOn(ctx, 34, 12, "rgba(24, 6, 14, .32)");
    fillRR(ctx, pad, cardY, cardW, cardH, 3 * u, C.cream);
    ctx.restore();
    paintLines(ctx, hs2, pad + cp, cardY + cp, C.burgundy, true);
    var yy = cardY + cp + headH;
    if (sup) { paintLines(ctx, sup, pad + cp, yy + 1.5 * u, C.ink); yy += 1.5 * u + supH; }
    ctaPill(ctx, o.cta, pad + cp, yy + 2.2 * u, 2.4 * u, C.burgundy, C.cream);
    if (price.found) {
      var r = 7.8 * u, cx = pad + cardW - 1.6 * u, cy = cardY + 1.2 * u;
      ctx.save(); ctx.translate(cx, cy); ctx.rotate(0.1);
      ctx.fillStyle = "rgba(24, 6, 14, .25)"; ctx.beginPath(); ctx.arc(0.5 * u, 0.7 * u, r, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = C.green; ctx.beginPath(); ctx.arc(0, 0, r, 0, Math.PI * 2); ctx.fill();
      single(ctx, price.first, 0, -r * 0.42, r * 1.75, r * 0.52, 700, false, C.cream, { minimum: 12, align: "center" });
      if (price.second) single(ctx, price.second, 0, r * 0.22, r * 1.7, r * 0.3, 700, false, C.cream, { minimum: 10, align: "center" });
      ctx.restore();
    }
  }

  /* Food grid: crops of the dish in a clean grid with one type tile. */
  function grid(ctx, o, u) {
    var w = o.w, h = o.h, pad = 3.4 * u, pb = pad + Math.max(1.7 * u, 15);
    var p = progress(o);
    var g = 1.4 * u;
    ctx.fillStyle = C.cream; ctx.fillRect(0, 0, w, h);
    var zoomBase = 1.02 + p * 0.035;
    function tile(x, y, tw, th, fx, fy, zoom) {
      fillRR(ctx, x, y, tw, th, 2 * u, C.white);
      cover(ctx, o.image, x, y, tw, th, { radius: 2 * u, focusX: fx, focusY: fy, zoom: zoom });
    }
    function textTile(x, y, tw, th) {
      fillRR(ctx, x, y, tw, th, 2.2 * u, C.burgundy);
      var cp = 3 * u;
      brand(ctx, x + cp, y + cp, 2.8 * u, C.cream, C.blush);
      var hs = fitText(ctx, o.brief.headline, tw - 2 * cp, th * 0.44, 5.6 * u, 700, false, 0.98, 2.4 * u);
      hs.weight = 700; hs.serif = false;
      if (!hs.fits) throw new Error("The headline is too long for this format.");
      paintLines(ctx, hs, x + cp, y + cp + 5.2 * u, C.cream, true);
      var ct = ctaSize(ctx, o.cta, 2.1 * u);
      ctaPill(ctx, o.cta, x + cp, y + th - cp - ct.h, 2.1 * u, C.cream, C.burgundy);
    }
    if (o.wide) {
      var cw = (w - 2 * pad - 2 * g) / 3, th = h - pad - pb;
      tile(pad, pad, cw, th, 0.22, 0.45, zoomBase * 1.16);
      textTile(pad + cw + g, pad, cw, th);
      tile(pad + 2 * (cw + g), pad, cw, th, 0.78, 0.55, zoomBase * 1.34);
    } else {
      var avail = h - pad - pb, rows = avail - 2 * g;
      var r1 = rows * 0.27, r2 = rows * 0.25, r3 = rows - r1 - r2;
      var tw = (w - 2 * pad - g) / 2;
      tile(pad, pad, tw, r1, 0.2, 0.4, zoomBase * 1.14);
      tile(pad + tw + g, pad, tw, r1, 0.8, 0.35, zoomBase * 1.3);
      var y2 = pad + r1 + g;
      fillRR(ctx, pad, y2, w - 2 * pad, r2, 2.2 * u, C.burgundy);
      var cp = 2.8 * u;
      brand(ctx, pad + cp, y2 + cp, 2.6 * u, C.cream, C.blush);
      var hs2 = fitText(ctx, o.brief.headline, w - 2 * pad - 2 * cp, r2 * 0.44, 5.2 * u, 700, false, 0.98, 2.2 * u);
      hs2.weight = 700; hs2.serif = false;
      if (!hs2.fits) throw new Error("The headline is too long for this format.");
      paintLines(ctx, hs2, pad + cp, y2 + cp + 4.4 * u, C.cream, true);
      var ct2 = ctaSize(ctx, o.cta, 2 * u);
      ctaPill(ctx, o.cta, w - pad - cp - ct2.w, y2 + r2 - cp - ct2.h, 2 * u, C.cream, C.burgundy);
      var y3 = y2 + r2 + g;
      tile(pad, y3, tw, r3, 0.35, 0.75, zoomBase * 1.22);
      tile(pad + tw + g, y3, tw, r3, 0.68, 0.65, zoomBase * 1.1);
    }
  }

  /* Story carousel: cover, story beat, call to action. */
  function story(ctx, o, u, card) {
    var w = o.w, h = o.h, pad = 5.4 * u, pb = pad + Math.max(1.7 * u, 15);
    var p = progress(o), sentence = firstSentence(o.brief.supporting_copy);
    function badge(active, dark) {
      var bw = 16 * u;
      fillRR(ctx, w - pad - bw, pad, bw, 6 * u, 3 * u, dark ? "rgba(255,246,236,.24)" : C.cream);
      dots(ctx, w - pad - bw / 2, pad + 3 * u, 3, active, dark ? C.cream : C.burgundy, dark ? "rgba(255,246,236,.5)" : "rgba(74,16,38,.28)");
    }
    if (card === 0) {
      ctx.fillStyle = C.cream; ctx.fillRect(0, 0, w, h);
      brand(ctx, pad, pad, 4.6 * u, C.burgundy, C.raspberry);
      badge(0, false);
      var ky = pad + 10 * u;
      if (o.brief.angle_title && o.brief.angle_title.toLowerCase() !== (o.brief.headline || "").toLowerCase()) { single(ctx, o.brief.angle_title, pad, ky, w - 2 * pad - 18 * u, 2.1 * u, 700, false, C.green, { minimum: 12 }); ky += 4.4 * u; }
      var hs = fitText(ctx, o.brief.headline, w - 2 * pad, h * 0.28, 10.4 * u, 700, false, 0.98, 4.4 * u);
      hs.weight = 700; hs.serif = false;
      if (!hs.fits) throw new Error("The headline is too long for this format.");
      paintLines(ctx, hs, pad, ky, C.burgundy, true);
      var top = Math.max(ky + heightOf(hs) + 2.4 * u, h * 0.42);
      cover(ctx, o.image, 0, top, w, h - top, { zoom: 1.01 + p * 0.045, focusY: 0.45 });
    } else if (card === 1) {
      cover(ctx, o.image, 0, 0, w, h, { zoom: 1.02 + p * 0.045, focusY: 0.45 });
      brandTag(ctx, pad, pad, 3 * u, C.burgundy, C.cream, C.blush);
      badge(1, false);
      var storyText = o.brief.scenario || o.brief.insight || o.brief.supporting_copy;
      var cp = 3.4 * u, cardW = w - 2 * pad;
      var ss = fitText(ctx, storyText, cardW - 2 * cp, h * 0.26, 5.4 * u, 700, false, 1.1, 2.8 * u);
      ss.weight = 700; ss.serif = false;
      if (!ss.fits) { ss = fitText(ctx, firstSentence(storyText), cardW - 2 * cp, h * 0.2, 5 * u, 700, false, 1.1, 2.6 * u); ss.weight = 700; ss.serif = false; }
      if (!ss.fits) throw new Error("The story text is too long to fit.");
      var sH = heightOf(ss);
      var sup2 = sentence ? fitText(ctx, sentence, cardW - 2 * cp, 8 * u, 2.3 * u, 500, false, 1.3, 12) : null;
      if (sup2) { sup2.weight = 500; sup2.serif = false; if (!sup2.fits) sup2 = null; }
      var supH2 = sup2 ? heightOf(sup2) : 0;
      var cardH = cp + sH + (sup2 ? 1.4 * u + supH2 : 0) + cp;
      var cardY = h - pb - cardH;
      ctx.save(); shadowOn(ctx, 34, 12, "rgba(24, 6, 14, .32)");
      fillRR(ctx, pad, cardY, cardW, cardH, 3 * u, C.cream);
      ctx.restore();
      paintLines(ctx, ss, pad + cp, cardY + cp, C.burgundy, true);
      if (sup2) paintLines(ctx, sup2, pad + cp, cardY + cp + sH + 1.4 * u, C.ink);
      dots(ctx, w / 2, h - pb + 0.2 * u, 3, 1, C.cream, "rgba(255,250,246,.55)");
    } else {
      ctx.fillStyle = C.burgundy; ctx.fillRect(0, 0, w, h);
      brand(ctx, pad, pad, 4.6 * u, C.cream, C.blush);
      badge(2, true);
      var r = 20 * u;
      circleImage(ctx, o.image, w * 0.72, h * 0.25, r, 1.08, 1.2 * u, C.cream);
      ctx.fillStyle = C.yellow; ctx.beginPath(); ctx.arc(w * 0.72 - r * 0.85, h * 0.25 - r * 0.8, 2.6 * u, 0, Math.PI * 2); ctx.fill();
      var hy = h * 0.46;
      var hs2 = fitText(ctx, o.brief.headline, w - 2 * pad, h * 0.2, 9 * u, 700, false, 0.98, 3.8 * u);
      hs2.weight = 700; hs2.serif = false;
      if (!hs2.fits) throw new Error("The headline is too long for this format.");
      paintLines(ctx, hs2, pad, hy, C.cream, true);
      var yy = hy + heightOf(hs2) + 1.8 * u;
      if (sentence) yy += block(ctx, sentence, pad, yy, w - 2 * pad - 6 * u, 8 * u, 2.5 * u, 500, false, C.softPink, 1.3, 13) + 2 * u;
      var ct = ctaSize(ctx, o.cta, 2.7 * u);
      ctaPill(ctx, o.cta, pad, h - pb - ct.h, 2.7 * u, C.cream, C.burgundy, { arrow: true });
      dots(ctx, w / 2, h - pb + 0.2 * u, 3, 2, C.cream, "rgba(255,250,246,.4)");
    }
  }

  function carouselFromFamily(ctx, o, u, card) {
    if (card === 0) return PAINT[o.family || "poster"](ctx, o, u);
    return story(ctx, Object.assign({}, o, { layout: "story" }), u, card);
  }

  var PAINT = {
    poster: poster, foodhero: foodhero, billboard: billboard, menu: menu, chat: chat,
    stickers: stickers, blocks: blocks, cards: cards, grid: grid, story: story
  };

  /* ---- choice of layout ---- */
  var ANGLE_HINTS = {
    after_the_meeting: "poster", the_order_list: "stickers", the_office_day: "cards",
    the_open_price: "menu", the_same_sandwich: "billboard", the_first_day: "poster",
    the_lift: "blocks", the_rainy_noon: "foodhero", the_office_fridge: "stickers",
    the_returning_bowl: "blocks", the_taste_question: "billboard", hello_nuremberg: "poster"
  };
  var ANGLE_PALETTE = {
    after_the_meeting: "poster_pink", the_first_day: "poster_mint", hello_nuremberg: "poster_cream",
    the_order_list: "poster_pink", the_office_fridge: "poster_blush"
  };

  function autoFor(brief, basis, format, persona) {
    if (format === "carousel") return "story";
    brief = brief || {};
    var angleKey = (basis && basis.angle) || "";
    var text = [brief.angle_title, brief.headline, brief.hook, brief.insight, brief.supporting_copy, brief.scenario].join(" ").toLowerCase();
    var price = /\d{1,3}[.,]\d{2}\s*€|€\s*\d{1,3}[.,]\d{2}|\bpreis|\bpreise|\bkosten|\bbudget|\bprice|\bprices|\bcost|\bplanbar|\bpredictable|\btransparent/.test(text + " " + (angleKey === "the_open_price" ? " preis" : ""));
    var compare = /\bstatt\b|\binstead\b|\bvs\b|\bvergleich|\bcomparison|\bgegenüber\b|\bversus\b/.test(text);
    var people = brief.people === "illustrative";
    var playful = /illustrat|collage|sticker|spielerisch|playful|humor|witzig|fun\b|fridge|kühlschrank|liste|list|zettel|notiz/.test(text);
    var finance = persona === "finance_controlling" || persona === "procurement";
    var score = { poster: 0, foodhero: 0, billboard: 0, menu: 0, chat: 0, stickers: 0, blocks: 0, cards: 0, grid: 0 };
    if (price) score.menu += 3;
    if (finance) { score.menu += 1; score.billboard += 0.5; }
    if (compare) score.billboard += 4;
    if (/\?/.test(brief.hook || "") || /chat|meeting|gespräch|conversation|frage|team|kolleg|colleague|pause/.test(text)) { score.chat += 2; if (persona === "office_workplace") score.chat += 1; }
    if (/auswahl|choice|variety|vielfalt|menge|dishes|gerichte|menu|speiseplan|wechselnd|changing|buffet|frisch|fresh/.test(text)) score.grid += 1.5;
    if (/neu\b|neue\b|new\b|launch|start|bald|soon|willkommen|welcome|first|erster/.test(text)) score.poster += 2;
    if (/mehrweg|packaging|verpackung|behälter|container|box|qualität|quality|produkt|product/.test(text)) score.blocks += 2;
    if (people) score.cards += 4;
    if (playful) score.stickers += 4;
    if (ANGLE_HINTS[angleKey] && score.hasOwnProperty(ANGLE_HINTS[angleKey])) score[ANGLE_HINTS[angleKey]] += 2;
    var byPersona = {
      office_workplace: ["poster", "chat"], hr_benefits: ["poster", "cards"],
      finance_controlling: ["menu", "billboard"], ceo_managing_director: ["poster", "foodhero"],
      procurement: ["billboard", "menu"], workplace_facility: ["blocks", "grid"]
    };
    (byPersona[persona] || []).forEach(function (key, index) { score[key] += index === 0 ? 1 : 0.5; });
    var best = "poster", bestScore = -1;
    ["poster", "billboard", "menu", "chat", "grid", "blocks", "cards", "foodhero", "stickers"].forEach(function (key) {
      if (score[key] > bestScore) { best = key; bestScore = score[key]; }
    });
    if (bestScore <= 0) best = (byPersona[persona] && byPersona[persona][0]) || "poster";
    return best;
  }

  function keysFor(format) {
    if (format === "carousel") return ORDER.slice();
    return ORDER.filter(function (key) { return key !== "story"; });
  }
  function nextKey(current, format) {
    var keys = keysFor(format);
    var at = keys.indexOf(current);
    return keys[(at + 1 + keys.length) % keys.length] || keys[0];
  }
  function names(lang) {
    var out = {};
    FAMILIES.forEach(function (item) { out[item.key] = lang === "de" ? item.de : item.en; });
    return out;
  }

  /* Only necessary disclosures are printed on the advert (fictional people); technical model
     attribution stays in the Creative Studio, the library record and the metadata. */
  function fictionTag(ctx, text, w, h, u) {
    if (!text) return;
    var size = Math.max(10, Math.round(1.02 * u));
    var probe = measureSingle(ctx, text, w * 0.72, size, 500, false, 8);
    var padX = size * 0.75, padY = size * 0.5;
    var boxW = probe.width + 2 * padX, boxH = probe.size * 1.25 + 2 * padY;
    var x = Math.round(2.6 * u), y = h - Math.max(1.4 * u, 10) - boxH;
    ctx.save();
    ctx.globalAlpha = 0.9;
    fillRR(ctx, x, y, boxW, boxH, boxH / 2, C.cream);
    ctx.restore();
    ctx.font = font(500, probe.size, false);
    ctx.fillStyle = C.burgundy;
    ctx.textBaseline = "middle"; ctx.textAlign = "left";
    ctx.fillText(probe.text, x + padX, y + boxH / 2 + 0.5);
    ctx.textBaseline = "top";
  }

  function draw(ctx, options) {
    var o = Object.assign({}, options);
    o.brief = o.brief || {};
    o.basis = o.basis || {};
    o.strings = o.strings || {};
    o.w = o.w || ctx.canvas.width;
    o.h = o.h || ctx.canvas.height;
    var u = Math.min(o.w, o.h) / 100;
    o.wide = o.w > o.h * 1.25;
    o.tall = o.h > o.w * 1.12;
    var format = o.format || "square";
    var family = o.layout || autoFor(o.brief, o.basis, format, o.persona);
    if (!PAINT[family]) family = "poster";
    o.palette = ANGLE_PALETTE[(o.basis && o.basis.angle) || ""] || (family === "poster" || family === "billboard" || family === "stickers" ? "poster_pink" : "");
    ctx.save();
    ctx.globalAlpha = 1;
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    shadowOff(ctx);
    try {
      ctx.clearRect(0, 0, o.w, o.h);
      if ((format === "carousel" || typeof o.cardIndex === "number") && o.cardIndex !== null && o.cardIndex !== undefined) {
        if (family === "story") story(ctx, o, u, o.cardIndex);
        else { o.family = family; carouselFromFamily(ctx, o, u, o.cardIndex); }
      } else {
        PAINT[family](ctx, o, u);
      }
      ctx.globalAlpha = 1;
      shadowOff(ctx);
      fictionTag(ctx, o.disclosure || "", o.w, o.h, u);
      return { ok: true, layout: family };
    } catch (error) {
      ctx.restore();
      return { ok: false, layout: family, error: (error && error.message) || "The advert could not be drawn." };
    }
  }

  window.bbCreativeLayouts = {
    FAMILIES: FAMILIES,
    keys: function (format) { return keysFor(format || "square"); },
    names: names,
    name: function (key, lang) { var item = FAMILIES.filter(function (f) { return f.key === key; })[0]; return item ? (lang === "de" ? item.de : item.en) : key; },
    autoFor: autoFor,
    nextKey: nextKey,
    draw: draw,
    priceInfo: priceInfo
  };
})();
