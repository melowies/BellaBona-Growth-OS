/* Research controls: the selection on the companies list, the start panel and the progress page.
   All states and texts come from the server; this file sends the clicks and asks for the next state. */
(function () {
  "use strict";

  var API = "/api/v1/research", PICKS = "bb.research.picks";

  function post(path, body) {
    return fetch(API + path, {
      method: "POST", headers: { "Accept": "application/json", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify(body || {})
    }).catch(function () { throw new Error("The application does not answer. Check that it is running."); }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "The request was refused (" + r.status + ")");
        return data;
      });
    });
  }

  /* The confirmation in the side drawer. */
  window.bbResearch = function (ids, trigger) {
    Alpine.store("drawer").show(trigger);
    document.getElementById("drawer-title").textContent = tr("Start research");
    document.querySelector(".drawer").setAttribute("aria-label", tr("Start research"));
    htmx.ajax("GET", "/partials/research/start?ids=" + ids.join(","), { target: "#drawer-body", swap: "innerHTML" }).catch(function () {});
  };
  function drawerFailed(e) {
    var target = e.detail.target;
    if (!target || target.id !== "drawer-body") return;
    var p = document.createElement("p");
    p.className = "research-error"; p.setAttribute("role", "alert"); p.textContent = tr("This could not be loaded. Close the panel and try again.");
    target.replaceChildren(p);
  }
  document.addEventListener("htmx:sendError", drawerFailed);
  document.addEventListener("htmx:responseError", drawerFailed);

  /* The results arrive after the page: a link to one of their sections is followed once they are there. */
  document.addEventListener("htmx:afterSettle", function (e) {
    if (!e.detail.elt.matches || !e.detail.elt.matches("[data-research-results]")) return;
    var to = /^#[\w-]+$/.test(location.hash) && document.getElementById(location.hash.slice(1));
    if (to && e.detail.elt.contains(to)) showFact(to);
  });
  function resultsFailed(e) {
    var target = e.detail.target;
    if (!target || !(target.matches("[data-research-results]") || target.id === "research-ranking" || target.id === "city-preview")) return;
    var p = document.createElement("p");
    p.className = "research-error"; p.setAttribute("role", "alert"); p.textContent = tr(target.id === "city-preview" ? "The next companies could not be loaded. Check the number of companies, or reload the page."
      : "The research results could not be loaded. Reload the page to try again.");
    target.replaceChildren(p);
  }
  document.addEventListener("htmx:sendError", resultsFailed);
  document.addEventListener("htmx:responseError", resultsFailed);

  /* From a point of the score to the evidence of its fact, which is opened and gets the focus. */
  function showFact(el) {
    if (el.tagName === "DETAILS") el.open = true;
    el.scrollIntoView({ block: el.tagName === "DETAILS" ? "center" : "start" });
    var to = el.querySelector("summary, h2[tabindex]");
    if (to) to.focus({ preventScroll: true });
  }
  document.addEventListener("click", function (e) {
    var link = e.target.closest && e.target.closest("a[data-fact]");
    var to = link && document.getElementById(link.getAttribute("href").slice(1));
    if (!to || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault(); history.pushState(null, "", link.getAttribute("href")); showFact(to);
  });

  /* Accept, reject and undo. The proposals are loaded again, and so are the parts of the page that show the company record. */
  var deciding = false;
  document.addEventListener("click", function (e) {
    var button = e.target.closest && e.target.closest("button[data-decide]");
    if (!button || deciding) return;
    var d = button.dataset;
    if (!d.conflict) { decide(button, {}); return; }
    Alpine.store("confirm").ask({
      title: "Replace what the company record says?", body: "Now: " + d.conflict + ". New: " + d.value + ". Undo brings the old value back.",
      confirmLabel: "Replace", cancelLabel: "Keep the record", onConfirm: function () { decide(button, { replace: true }); }
    });
  });
  function decide(button, body) {
    var area = button.closest("[data-research-results]"), key = button.dataset.key;
    deciding = true;
    post("/companies/" + area.dataset.researchResults + button.dataset.decide, body).then(function (r) {
      var said = { accepted: "Accepted and copied to the company record", rejected: "Rejected. It is no longer used", undone: "Decision undone" }[r.state];
      if (r.score_updated === false) Alpine.store("toast").push(said + ", but the score could not be calculated again.", "warning");
      else Alpine.store("toast").push(said, "success");
    }, function (e) { Alpine.store("toast").push(e.message, "error"); }).then(function () { return refreshAll(area); }).then(function () {
      deciding = false;
      var to = area.querySelector('button[data-key="' + key + '"]');
      for (var el = to && to.parentElement; el && el !== area; el = el.parentElement) if (el.tagName === "DETAILS") el.open = true;
      to = to || area.querySelector("h2[tabindex]");
      if (to) { to.focus({ preventScroll: true }); to.scrollIntoView({ block: "nearest" }); }
    });
  }
  /* The proposals are loaded again. Facts that are still open stay selected. */
  function refreshAll(area) {
    var kept = picked(area);
    return Promise.all([refreshRecord(), htmx.ajax("GET", area.getAttribute("hx-get"), { target: area, swap: "innerHTML" })]).catch(function () {
      Alpine.store("toast").push("The page could not be brought up to date. Reload it.", "error");
    }).then(function () {
      boxes(area).forEach(function (b) { b.checked = kept.indexOf(b.dataset.pick) >= 0; });
      showPicked(area);
    });
  }

  /* Several facts at once: select them, compare them with their quotations in the drawer, then decide. */
  function boxes(area) { return Array.prototype.slice.call(area.querySelectorAll("input[data-pick]")); }
  function picked(area) { return boxes(area).filter(function (b) { return b.checked; }).map(function (b) { return b.dataset.pick; }); }
  function showPicked(area) {
    var bar = area.querySelector("#review-bar");
    if (!bar) return;
    var n = picked(area).length, limit = +bar.dataset.limit;
    bar.hidden = !n;
    bar.querySelector("[data-pick-count]").textContent = tr(n === 1 ? "1 fact selected" : n + " facts selected") + (n >= limit ? tr(", the most for one review") : "");
    boxes(area).forEach(function (b) { b.disabled = !b.checked && n >= limit; });
  }
  document.addEventListener("change", function (e) {
    if (e.target.matches && e.target.matches("input[data-pick]")) showPicked(e.target.closest("[data-research-results]"));
  });
  document.addEventListener("click", function (e) {
    var on = e.target.closest && e.target.closest("[data-pick-simple], [data-pick-none], [data-review-open], [data-review-do]");
    if (!on) return;
    if (on.dataset.reviewDo) { decideMany(on); return; }
    var area = on.closest("[data-research-results]"), limit = +area.querySelector("#review-bar").dataset.limit, n = 0;
    if (on.dataset.reviewOpen !== undefined) {
      Alpine.store("drawer").show(on);
      document.getElementById("drawer-title").textContent = tr("Review facts");
      document.querySelector(".drawer").setAttribute("aria-label", tr("Review facts"));
      htmx.ajax("GET", "/partials/research/company/" + area.dataset.researchResults + "/review?keys=" + picked(area).join(","), { target: "#drawer-body", swap: "innerHTML" }).catch(function () {});
      return;
    }
    var all = on.dataset.pickSimple !== undefined;
    boxes(area).forEach(function (b) { b.checked = all && b.dataset.simple !== undefined && n < limit; n += b.checked; });
    showPicked(area);
    if (all && !n) Alpine.store("toast").push("Every open fact needs a closer look. Select the facts one by one.", "info");
    if (!all) area.querySelector("#pick-simple").focus();
  });
  function decideMany(button) {
    var review = button.closest("[data-review]"), accept = button.dataset.reviewDo === "accept";
    var items = Array.prototype.slice.call(review.querySelectorAll("[data-review-key]")).filter(function (li) { return !accept || li.dataset.leftOut === undefined; });
    var result = review.querySelector("[data-review-result]"), buttons = review.querySelectorAll("[data-review-do]");
    if (deciding) return;
    deciding = true;
    buttons.forEach(function (b) { b.disabled = true; });
    result.textContent = tr(accept ? "Checking and accepting\u2026" : "Rejecting\u2026");
    var area = document.querySelector('[data-research-results="' + review.dataset.review + '"]');
    post("/companies/" + review.dataset.review + "/decisions", { accept: accept, keys: items.map(function (li) { return li.dataset.reviewKey; }) }).then(function (r) {
      var said = tr(accept ? (r.decided === 1 ? "1 fact accepted" : r.decided + " facts accepted") : (r.decided === 1 ? "1 fact rejected" : r.decided + " facts rejected"));
      if (r.score_updated === false) said += tr(", but the score could not be calculated again");
      if (!r.skipped) { Alpine.store("toast").push(said + ".", r.score_updated === false ? "warning" : "success"); return true; }
      // What was left undecided stays in view, each with its reason.
      result.textContent = said + ". " + tr(r.skipped + " left undecided:");
      var list = document.createElement("ul");
      r.results.forEach(function (one) {
        if (one.state !== "skipped") return;
        var li = document.createElement("li"), of = items.filter(function (i) { return i.dataset.reviewKey === one.key; })[0];
        li.textContent = (of ? of.querySelector("h3").textContent + ": " : "") + one.reason;
        list.appendChild(li);
      });
      result.appendChild(list);
      buttons.forEach(function (b) { b.remove(); });
      review.querySelector("[data-review-close]").textContent = tr("Close");
      result.scrollIntoView({ block: "nearest" });
      return false;
    }, function (e) {
      result.textContent = e.message; buttons.forEach(function (b) { b.disabled = false; });
      return false;
    }).then(function (close) {
      return refreshAll(area).then(function () {
        deciding = false;
        if (!close) return;
        Alpine.store("drawer").close();
        var to = area.querySelector("h2[tabindex]");
        if (to) to.focus({ preventScroll: true });
      });
    });
  }

  function refreshRecord() {
    return fetch(location.pathname + location.search, { credentials: "same-origin" }).then(function (r) {
      if (!r.ok) throw new Error(String(r.status));
      return r.text();
    }).then(function (html) {
      var fresh = new DOMParser().parseFromString(html, "text/html");
      ["live-stage", "live-profile", "live-record"].forEach(function (id) {
        var old = document.getElementById(id), now = fresh.getElementById(id);
        if (old && now) old.replaceWith(now);
      });
    });
  }

  document.addEventListener("alpine:init", function () {
    /* Companies picked for one job. Kept for this browser tab, across paging, sorting and filters. */
    var saved = [];
    try { saved = JSON.parse(sessionStorage.getItem(PICKS)) || []; } catch (e) {}
    Alpine.store("picks", {
      items: Array.isArray(saved) ? saved : [], limit: 0,
      get count() { return this.items.length; },
      get full() { return this.items.length >= this.limit; },
      ids: function () { return this.items.map(function (i) { return i.id; }); },
      has: function (id) { return this.items.some(function (i) { return i.id === id; }); },
      set: function (id, name, on) {
        var others = this.items.filter(function (i) { return i.id !== id; });
        this.items = on && others.length < this.limit ? others.concat({ id: id, name: name }) : others;
        this._save();
      },
      setLimit: function (n) { this.limit = n; if (this.items.length > n) { this.items = this.items.slice(0, n); this._save(); } },
      clear: function () { this.items = []; this._save(); },
      _save: function () { try { sessionStorage.setItem(PICKS, JSON.stringify(this.items)); } catch (e) {} },
    });
    Alpine.store("job", { active: false });

    Alpine.data("researchStart", function (ids) {
      return {
        busy: false, error: "",
        start: function () {
          var self = this;
          this.busy = true; this.error = "";
          post("/jobs", { company_ids: ids }).then(function () { Alpine.store("picks").clear(); window.location.href = "/research"; })
            .catch(function (e) { self.error = e.message; self.busy = false; });
        },
      };
    });

    Alpine.data("researchCity", function () {
      return {
        search: false, touched: false, busy: false, error: "",
        /* The search is only suggested if the city has too few companies left, and a choice of the user is kept. */
        shown: function () {
          var el = this.$root.querySelector("[data-left]");
          if (el && !this.touched) this.search = +el.dataset.left < +el.dataset.count;
        },
        start: function () {
          var self = this, f = this.$root.elements;
          if (!this.$root.reportValidity()) return;
          this.busy = true; this.error = "";
          post("/city", { city: f.city.value, count: +f.count.value, search: this.search }).then(function () { window.location.href = "/research"; })
            .catch(function (e) { self.error = e.message; self.busy = false; });
        },
      };
    });

    Alpine.data("researchRanking", function () {
      return {
        busy: false, _held: "",
        /* The new list replaces the button that was pressed, and hides it until Alpine has seen it. */
        settled: function () {
          var id = this._held;
          this._held = "";
          if (id && document.activeElement === document.body) this.$nextTick(function () { var to = document.getElementById(id); if (to) to.focus({ preventScroll: true }); });
        },
        /* Scores are brought up to date once a day. After a correction on the same day this asks for all of them again. */
        recalculate: function () {
          var self = this;
          if (this.busy) return;
          this.busy = true;
          this._held = this.$root.contains(document.activeElement) ? document.activeElement.id : "";
          post("/ranking/recalculate").then(function (r) {
            htmx.trigger("#research-ranking", "ranking");
            Alpine.store("toast").push(r.calculated === 1 ? "1 score calculated again" : r.calculated + " scores calculated again", "success");
          }).catch(function (e) { Alpine.store("toast").push(e.message, "error"); }).then(function () { self.busy = false; });
        },
      };
    });

    Alpine.data("researchProgress", function (url) {
      return {
        lost: false, busy: false, said: "", _last: null, _timer: null, _ask: 0, _turn: 0, _saidAt: 0, _sayTimer: null, _held: null,
        init: function () {
          var self = this;
          this._read();
          this._visible = function () { if (document.hidden) clearTimeout(self._timer); else self.refresh(); };
          document.addEventListener("visibilitychange", this._visible);
        },
        destroy: function () { this._turn++; clearTimeout(this._timer); clearTimeout(this._sayTimer); document.removeEventListener("visibilitychange", this._visible); },
        _read: function () {
          var el = this.$refs.view.firstElementChild;
          this._ask = +el.dataset.askAgain;
          var was = Alpine.store("job").active;
          Alpine.store("job").active = el.dataset.active === "true";
          if (was && !Alpine.store("job").active) htmx.trigger("#research-ranking", "ranking");  // the job has new scores
          this._say(el.dataset.announce);
          this._next(this._ask);
        },
        _next: function (seconds) {
          var self = this;
          clearTimeout(this._timer);
          if (seconds && !document.hidden) this._timer = setTimeout(function () { self.refresh(); }, seconds * 1000);
        },
        /* Read out only changes, and at most every 10 seconds. */
        _say: function (text) {
          var self = this, wait = this._saidAt + 10000 - Date.now();
          clearTimeout(this._sayTimer);
          if (!text || text === this.said) return;
          if (wait > 0) { this._sayTimer = setTimeout(function () { self._say(text); }, wait); return; }
          this.said = text; this._saidAt = Date.now();
        },
        refresh: function () {
          var self = this, turn = ++this._turn;
          clearTimeout(this._timer);
          return fetch(url, { credentials: "same-origin", signal: AbortSignal.timeout(20000) }).then(function (r) {
            if (!r.ok) throw new Error(String(r.status));
            return r.text();
          }).then(function (html) {
            if (turn !== self._turn) return;
            self.lost = false;
            if (html !== self._last) { self._last = html; self._show(html); self._read(); } else { self._next(self._ask); self._focus(self._held); }
            self._held = null;
          }).catch(function () {
            if (turn !== self._turn) return;
            self.lost = true; self._next(3);
          });
        },
        /* The markup is rendered and escaped by the server. Focus stays on its button, or moves to the one that took its place. */
        _show: function (html) {
          var view = this.$refs.view, had = view.contains(document.activeElement) ? document.activeElement.id : this._held;
          var open = Array.prototype.map.call(view.querySelectorAll("details[open]"), function (d) { return d.id; });
          view.replaceChildren.apply(view, new DOMParser().parseFromString(html, "text/html").body.children);
          open.forEach(function (d) { var el = document.getElementById(d); if (el) el.open = true; });
          this._focus(had);
        },
        /* `id` is null if the focus was elsewhere, and empty for an element without one. */
        _focus: function (id) {
          var view = this.$refs.view;
          if (id === null || (document.activeElement !== document.body && !view.contains(document.activeElement))) return;
          this.$nextTick(function () {
            var to = (id && document.getElementById(id)) || view.querySelector("[data-control]") || view.querySelector("h2");
            if (to) to.focus({ preventScroll: true });
          });
        },
        control: function (path) {
          var self = this;
          if (this.busy) return;
          // The browser takes the focus from a button that is disabled, so its place is noted first.
          if (this.$refs.view.contains(document.activeElement)) this._held = document.activeElement.id;
          this.busy = true;
          post(path).catch(function (e) { Alpine.store("toast").push(e.message, "error"); }).then(function () { self.busy = false; return self.refresh(); });
        },
        cancel: function (id, searching) {
          var self = this;
          Alpine.store("confirm").ask({
            title: "Cancel this job?", confirmLabel: "Cancel job", cancelLabel: "Keep the job", onConfirm: function () { self.control("/jobs/" + id + "/cancel"); },
            body: searching ? "The search for companies stops too. Companies saved so far are kept." : "Finished results are kept."
          });
        },
      };
    });
  });
})();
