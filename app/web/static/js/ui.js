/* Bella&Bona Growth OS - small UI layer on top of Alpine and htmx. No other dependencies. */
(function () {
  "use strict";

  /* Texts of the scripts. English is the key; base.html puts the German entries of app/i18n/de/scripts.yaml in BB_TEXTS. */
  var texts = window.BB_TEXTS || {}, language = document.documentElement.lang || "en";
  window.bbLocale = language === "de" ? "de-DE" : "en-GB";
  /* A key with {placeholders} also matches the finished sentence. A placeholder starting with t_ is translated itself. */
  var patterns = Object.keys(texts).filter(function (k) { return /\{\w+\}/.test(k) && k.replace(/\{\w+\}|\W/g, "").length > 3; })
    .sort(function (a, b) { return b.replace(/\{\w+\}/g, "").length - a.replace(/\{\w+\}/g, "").length; })
    .map(function (key) {
      var names = [], source = key.split(/(\{\w+\})/).map(function (part) {
        var name = /^\{(\w+)\}$/.exec(part);
        if (name) { names.push(name[1]); return "([\\s\\S]+?)"; }
        return part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      }).join("");
      return { is: new RegExp("^" + source + "$"), names: names, to: texts[key] };
    });
  window.tr = function (text, values) {
    var out = Object.prototype.hasOwnProperty.call(texts, text) ? texts[text] : text;
    if (!values && out === text && typeof text === "string") {
      for (var i = 0; i < patterns.length; i++) {
        var found = patterns[i].is.exec(text);
        if (!found) continue;
        values = {};
        patterns[i].names.forEach(function (name, n) { values[name] = name.indexOf("t_") === 0 ? window.tr(found[n + 1]) : found[n + 1]; });
        out = patterns[i].to;
        break;
      }
    }
    return values ? out.replace(/\{(\w+)\}/g, function (all, name) { return name in values ? values[name] : all; }) : out;
  };

  /* Switching the language loads the page again. What was typed, opened and scrolled to is kept for that one load. */
  var KEPT = "bb.switch";
  function fields() {
    var seen = {};
    return Array.prototype.map.call(document.querySelectorAll("#page input, #page select, #page textarea"), function (el) {
      var name = el.id || el.name || el.tagName;
      seen[name] = (seen[name] || 0) + 1;
      return { el: el, key: name + "~" + seen[name], tick: el.type === "checkbox" || el.type === "radio" };
    }).filter(function (f) { return ["hidden", "file", "password", "submit", "button"].indexOf(f.el.type) < 0; });
  }
  function keepState() {
    var state = { at: location.pathname, y: window.scrollY, values: {}, open: [] };
    fields().forEach(function (f) { state.values[f.key] = f.tick ? f.el.checked : f.el.value; });
    document.querySelectorAll("#page details").forEach(function (d, i) { if (d.open) state.open.push(i); });
    try { sessionStorage.setItem(KEPT, JSON.stringify(state)); } catch (e) {}
  }
  function restoreState() {
    var state = null;
    try { state = JSON.parse(sessionStorage.getItem(KEPT)); sessionStorage.removeItem(KEPT); } catch (e) {}
    if (!state || state.at !== location.pathname) return;
    fields().forEach(function (f) {
      var value = state.values[f.key];
      if (value === undefined || (f.tick ? f.el.checked : f.el.value) === value) return;
      if (f.tick) f.el.checked = value; else f.el.value = value;
      ["input", "change"].forEach(function (name) { f.el.dispatchEvent(new Event(name, { bubbles: true })); });
    });
    var details = document.querySelectorAll("#page details");
    state.open.forEach(function (i) { if (details[i]) details[i].open = true; });
    window.scrollTo(0, state.y);
  }
  document.addEventListener("alpine:initialized", function () { setTimeout(restoreState, 60); });
  document.addEventListener("click", function (e) {
    var link = e.target.closest("a[data-language]"); // the outreach view names its own language the same way
    if (!link) return;
    e.preventDefault();
    if (link.classList.contains("is-current")) return;
    function go() {
      keepState();
      location.assign("/context/language?lang=" + link.dataset.language + "&next=" + encodeURIComponent(location.pathname + location.search));
    }
    /* A page can say what a reload would end, for example a running call. */
    var busy = window.bbBusy && window.bbBusy();
    if (busy) Alpine.store("confirm").ask({ title: "Switch the language now?", body: busy, confirmLabel: "Switch", onConfirm: go }); else go();
  });

  function lastRefreshStamp() {
    var el = document.getElementById("last-refresh-time");
    if (!el) return;
    var now = new Date();
    el.dateTime = now.toISOString();
    el.textContent = now.toLocaleTimeString(window.bbLocale, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  /* To where the focus was. A part of the page that was loaded again has a new element with the same id. */
  function giveFocusBack(el) {
    if (el && !el.isConnected && el.id) el = document.getElementById(el.id);
    if (el && el.focus) el.focus();
  }

  document.addEventListener("alpine:init", function () {
    /* Top navigation: dropdown menus, account menu and the mobile panel. */
    Alpine.data("topnav", function () {
      return {
        open: null,
        mobile: false,
        toggle: function (id) { this.open = this.open === id ? null : id; },
        closeAll: function () { this.open = null; this.mobile = false; },
      };
    });

    Alpine.store("toast", {
      items: [],
      _id: 0,
      /* success, info, warning or error. Problems stay long enough to be read. */
      push: function (message, type, title) {
        var self = this, id = ++this._id;
        type = type || "info";
        this.items.push({ id: id, message: tr(message), type: type, title: tr(title || "") });
        setTimeout(function () { self.dismiss(id); }, type === "warning" || type === "error" ? 15000 : 5000);
      },
      dismiss: function (id) { this.items = this.items.filter(function (t) { return t.id !== id; }); },
    });

    Alpine.store("drawer", {
      open: false,
      _returnFocus: null,
      show: function (trigger) {
        var body = document.getElementById("drawer-body");
        if (body) body.innerHTML = '<div class="skeleton-block" aria-label="' + tr("Loading") + '"><div class="skeleton" style="width:60%"></div><div class="skeleton" style="width:90%"></div><div class="skeleton" style="width:75%"></div></div>';
        this._returnFocus = trigger || document.activeElement;
        this.open = true;
        setTimeout(function () { var b = document.getElementById("drawer-close"); if (b) b.focus(); }, 30);
      },
      close: function () {
        this.open = false;
        giveFocusBack(this._returnFocus);
      },
    });

    Alpine.store("confirm", {
      open: false, title: "", body: "", confirmLabel: "Confirm", cancelLabel: "Cancel", _cb: null, _returnFocus: null,
      ask: function (opts) {
        this.title = tr(opts.title); this.body = tr(opts.body);
        this.confirmLabel = tr(opts.confirmLabel || "Confirm");
        this.cancelLabel = tr(opts.cancelLabel || "Cancel");
        this._cb = opts.onConfirm; this._returnFocus = document.activeElement; this.open = true;
        setTimeout(function () { var b = document.querySelector(".dialog-actions .btn"); if (b) b.focus(); }, 30);
      },
      accept: function () { var cb = this._cb; this._close(); if (cb) cb(); },
      cancel: function () { this._close(); },
      _close: function () {
        if (!this.open) return;
        this.open = false;
        giveFocusBack(this._returnFocus);
      },
    });

    /* Which language new texts for customers start with. Pages that offer the choice themselves listen to the event. */
    Alpine.data("contentLanguage", function (current) {
      return {
        current: current, busy: false,
        choose: function (code) {
          var self = this;
          if (code === this.current) return;
          this.busy = true;
          fetch("/context/content-language", { method: "POST", headers: { "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify({ language: code }) })
            .then(function (r) { if (!r.ok) throw new Error(); self.current = code; window.dispatchEvent(new CustomEvent("content-language", { detail: code })); Alpine.store("toast").push("Saved. New texts start in this language.", "success"); })
            .catch(function () { Alpine.store("toast").push("The language could not be saved.", "error"); })
            .finally(function () { self.busy = false; });
        },
      };
    });

    /* Sortable, filterable ranked table over server-rendered rows. */
    Alpine.data("rankedTable", function () {
      return {
        q: "", stage: "", includeSimulated: false, sortKey: "score", sortDir: "desc",
        visibleCount: 0,
        init: function () { if (this.$refs.body) this.apply(); },
        sort: function (key) {
          this.sortDir = this.sortKey === key && this.sortDir === "desc" ? "asc" : "desc";
          this.sortKey = key; this.apply();
        },
        ariaSort: function (key) { return this.sortKey === key ? (this.sortDir === "asc" ? "ascending" : "descending") : null; },
        /* As in the other company tables, a click anywhere on the row opens the company. */
        openRow: function (e) {
          var row = e.target.closest("tr[data-row]");
          if (row && !e.target.closest("a, button") && !String(window.getSelection())) row.querySelector("[data-drawer]").click();
        },
        apply: function () {
          var body = this.$refs.body; if (!body) return; var rows = Array.prototype.slice.call(body.querySelectorAll("tr[data-row]"));
          var key = this.sortKey, dir = this.sortDir === "asc" ? 1 : -1, q = this.q.trim().toLowerCase();
          rows.sort(function (a, b) {
            var av = a.dataset["s" + key], bv = b.dataset["s" + key];
            var an = av === "" || av === undefined, bn = bv === "" || bv === undefined;
            if (an && bn) return 0; if (an) return 1; if (bn) return -1;     /* unknown values always last */
            var x = isNaN(+av) ? av.toLowerCase() : +av, y = isNaN(+bv) ? bv.toLowerCase() : +bv;
            return x < y ? -dir : x > y ? dir : 0;
          });
          var shown = 0, self = this;
          rows.forEach(function (r) {
            var ok = (self.includeSimulated || r.dataset.simulated !== "1") &&
                     (!self.stage || r.dataset.stage === self.stage) &&
                     (!q || r.dataset.name.indexOf(q) !== -1);
            r.hidden = !ok; if (ok) shown++;
            body.appendChild(r);
          });
          this.visibleCount = shown;
        },
      };
    });

    /* Repeated evidence: one line per group, opened one by one or all together. */
    Alpine.data("evidenceGroups", function (count) {
      return {
        open: Array(count).fill(false),
        get allOpen() { return this.open.every(Boolean); },
        toggle: function (i) { this.open[i] = !this.open[i]; },
        toggleAll: function () { this.open = Array(count).fill(!this.allOpen); },
      };
    });

    /* Server-rendered data table: density and visible columns per browser, and a form that follows the loaded state. */
    Alpine.data("dataTable", function (name, hiddenByDefault) {
      var key = "bb.table." + name, saved = {};
      try { saved = JSON.parse(localStorage.getItem(key)) || {}; } catch (e) {}
      return {
        density: saved.density === "compact" ? "compact" : "comfortable",
        hidden: Array.isArray(saved.hidden) ? saved.hidden : hiddenByDefault.slice(),
        columnsOpen: false, filtersOpen: false, failedUrl: null,
        init: function () {
          var self = this, root = this.$root;
          root.addEventListener("htmx:load", function () { self.failedUrl = null; self.syncForm(); self.fit(); });
          ["htmx:responseError", "htmx:sendError"].forEach(function (n) {
            root.addEventListener(n, function (e) { self.failedUrl = e.detail.pathInfo.finalRequestPath || e.detail.pathInfo.requestPath; });
          });
          root.addEventListener("click", function (e) {
            var row = e.target.closest("tr[data-href]");
            if (!row || e.target.closest("a, button, input, label") || String(window.getSelection())) return;
            if (e.ctrlKey || e.metaKey) window.open(row.dataset.href, "_blank", "noopener"); else window.location.href = row.dataset.href;
          });
          this._fit = function () { self.fit(); };
          window.addEventListener("resize", this._fit);
          this.$watch("density", this._fit); this.$watch("hidden", this._fit);
          this.$nextTick(this._fit);
          if (document.fonts) document.fonts.ready.then(this._fit);
        },
        destroy: function () { window.removeEventListener("resize", this._fit); },
        save: function () { try { localStorage.setItem(key, JSON.stringify({ density: this.density, hidden: this.hidden })); } catch (e) {} },
        setDensity: function (d) { this.density = d; this.save(); },
        toggleColumn: function (c) { this.hidden = this.hidden.includes(c) ? this.hidden.filter(function (h) { return h !== c; }) : this.hidden.concat(c); this.save(); },
        resetColumns: function () { this.hidden = hiddenByDefault.slice(); this.save(); },
        lastColumn: function () {
          var self = this, shown = Array.prototype.map.call(this.$root.querySelectorAll("th[data-col]"), function (th) { return th.dataset.col; });
          return shown.filter(function (c) { return !self.hidden.includes(c); }).pop() || null;
        },
        submit: function () { this.$refs.form.requestSubmit(); },
        setSize: function (n) { this.$refs.form.elements.size.value = n; this.submit(); },
        setSort: function (v) { var f = this.$refs.form.elements, p = v.split(":"); f.sort.value = p[0]; f.dir.value = p[1]; },
        /* Chips, headers and paging are links, so the form has to take over what they changed. Text being typed is left alone. */
        syncForm: function () {
          var results = this.$root.querySelector("[data-state]"), form = this.$refs.form;
          if (!results || !form) return;
          var state = JSON.parse(results.dataset.state);
          Object.keys(state).forEach(function (k) {
            var el = form.elements[k];
            if (!el || el === document.activeElement && k === "q") return;
            el.value = state[k];
            if (el.classList && el.tagName === "SELECT") el.classList.toggle("is-set", !!state[k]);
          });
          this.$refs.phoneSort.value = state.sort + ":" + state.dir;
        },
        /* Only a table wider than the page gets its own scroll area; otherwise the header sticks to the page. */
        fit: function () {
          var self = this;
          this.$nextTick(function () {
            var frame = self.$root.querySelector(".data-frame"), table = frame && frame.querySelector("table");
            if (!frame) return;
            var left = frame.scrollLeft, top = frame.scrollTop;
            frame.classList.remove("is-scrolling");
            var wide = !!table && window.innerWidth > 720 && table.offsetWidth > frame.clientWidth + 1;
            frame.classList.toggle("is-scrolling", wide);
            if (wide) { frame.scrollLeft = left; frame.scrollTop = top; }
            if (wide) { frame.tabIndex = 0; frame.setAttribute("role", "region"); frame.setAttribute("aria-label", tr("Table, scrollable")); }
            else ["tabindex", "role", "aria-label"].forEach(function (a) { frame.removeAttribute(a); });
          });
        },
      };
    });

    /* Settings tabs with arrow-key navigation and URL hash persistence. */
    Alpine.data("tabs", function (initial, known) {
      var wanted = (location.hash || "").replace("#", "");
      return {
        tab: wanted && (!known || known.indexOf(wanted) >= 0) ? wanted : initial,
        select: function (id) { this.tab = id; history.replaceState(null, "", "#" + id); },
        key: function (e, ids) {
          var i = ids.indexOf(this.tab);
          if (e.key === "ArrowRight") i = (i + 1) % ids.length;
          else if (e.key === "ArrowLeft") i = (i - 1 + ids.length) % ids.length;
          else if (e.key === "Home") i = 0;
          else if (e.key === "End") i = ids.length - 1;
          else return;
          e.preventDefault(); this.select(ids[i]);
          var btn = document.getElementById("tab-" + ids[i]); if (btn) btn.focus();
        },
      };
    });

    /* Funnel hover/focus detail. */
    Alpine.data("funnel", function () {
      return { view: "chart", active: null };
    });
  });

  /* Refresh feedback: stamp time only after a successful response. */
  document.addEventListener("DOMContentLoaded", lastRefreshStamp);
  /* Lists change the address without a page load: refresh what is shown now, not what was first opened. */
  document.addEventListener("htmx:configRequest", function (e) {
    if (e.detail.elt.id === "refresh-btn") e.detail.path = window.location.pathname + window.location.search;
  });
  document.addEventListener("htmx:afterRequest", function (e) {
    var t = e.detail && e.detail.elt;
    if (t && t.id === "refresh-btn") {
      if (e.detail.successful) { lastRefreshStamp(); if (window.Alpine) Alpine.store("toast").push("Data refreshed", "success"); }
      else if (window.Alpine) Alpine.store("toast").push("Refresh failed. Showing the last loaded data.", "error");
    }
  });
  document.addEventListener("htmx:responseError", function (e) {
    var t = e.detail && e.detail.elt;
    if (t && t.closest && t.closest("#drawer-body")) return;
    if (t && t.dataset && t.dataset.drawer !== undefined && window.Alpine) {
      Alpine.store("toast").push("Could not load company details.", "error");
    }
  });
  window.bbClearPreferences = function () {
    try { ["bb.guide", "bb.sidebar", "bb.table.companies", "bb.table.discover"].forEach(function (k) { localStorage.removeItem(k); }); } catch (e) {}
    window.location.assign("/context/reset?next=" + encodeURIComponent(location.pathname + location.search));
  };
})();
