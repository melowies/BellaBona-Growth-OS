/* Outreach drafts: sends the clicks and loads the view again. All texts and states come from the server. Nothing here sends a message. */
(function () {
  "use strict";
  var busy = false;

  function view() { return document.querySelector("[data-outreach]"); }
  function toast(text, kind) { Alpine.store("toast").push(text, kind); }
  function post(path, body) {
    return fetch("/api/v1/outreach/" + view().dataset.outreach + path, {
      method: "POST", headers: { "Accept": "application/json", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify(body || {})
    }).catch(function () { throw new Error("The application does not answer. Check that it is running."); }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok && data.problems) throw new Error(tr(data.detail) + " " + data.problems.map(function (p) { return tr(p); }).join("; "));
        if (!r.ok) { var e = new Error(typeof data.detail === "string" ? data.detail : "The request was refused (" + r.status + ")"); e.status = r.status; throw e; }
        return data;
      });
    });
  }
  function reload(focus) {
    var d = view().dataset, url = "/outreach?space=" + d.outreach + "&language=" + d.language + (d.company ? "&company=" + d.company + "&persona=" + d.persona : "");
    return htmx.ajax("GET", url, { target: "#outreach-view", swap: "innerHTML" }).then(function () {
      history.replaceState(null, "", url);
      var to = focus && document.getElementById(focus);
      if (to) { to.focus({ preventScroll: true }); to.scrollIntoView({ block: "nearest" }); }
    });
  }
  function useAI() { var box = document.querySelector("[data-use-ai]"); return !!box && box.checked; }
  function hold(on, text) {
    busy = on;
    var line = document.querySelector("[data-busy]");
    if (line) line.textContent = on ? text : "";
    view().classList.toggle("is-busy", on);
    view().setAttribute("aria-busy", on ? "true" : "false");
  }
  function run(promise, said, focus, waiting) {
    hold(true, waiting || "");
    return promise.then(function (r) { toast(typeof said === "function" ? said(r) : said, r.ai_problem ? "warning" : "success"); return reload(focus); }, function (e) {
      toast(e.message, "error");
      if (e.status === 409) return reload(focus);
    }).then(function () { hold(false); }, function () { hold(false); toast("The page could not be brought up to date. Reload it.", "error"); });
  }
  function ask(title, body, label, then) { Alpine.store("confirm").ask({ title: title, body: body, confirmLabel: label, cancelLabel: "Keep them", onConfirm: then }); }
  function written(r) { return r.ai_problem ? "Written from templates. " + r.ai_problem : "Drafts written"; }

  function writeCompany() {
    var d = view().dataset, settled = !!document.querySelector('[data-settled="true"]'), ai = useAI();
    function go() {
      var body = { persona: d.persona, language: d.language, use_ai: ai, replace: settled }, path = "/generate", own = {}, any = false;
      document.querySelectorAll("#outreach-view [data-own-text]").forEach(function (f) { if (f.value.trim()) { own[f.dataset.ownText] = f.value.trim(); any = true; } });
      if (any) { body.texts = own; path = "/generate-own"; }
      run(post("/companies/" + d.company + path, body), written, "out-company", ai ? "Writing with the local model. This can take a minute." : "Writing");
    }
    if (settled) ask("Replace approved or edited drafts?", "All six " + d.languageName + " messages for this persona are written again and need a new approval. The old texts stay in the history.", "Write again", go);
    else go();
  }

  /* One company after the other: the local model answers one question at a time. */
  function writeAll() {
    var left = Array.prototype.slice.call(document.querySelectorAll('[data-item][data-messages="0"]')), line = document.querySelector("[data-write-progress]"), all = left.length, failed = 0, ai = useAI(), language = view().dataset.language;
    if (!all) { toast("Every company in this list has " + view().dataset.languageName + " drafts", "info"); return; }
    hold(true, "");
    (function next(n) {
      if (!left.length) {
        return reload().then(function () { hold(false); toast(failed ? failed + " of " + all + (all === 1 ? " company" : " companies") + " could not be written" : "Drafts written for " + all + (all === 1 ? " company" : " companies"), failed ? "error" : "success"); });
      }
      var item = left.shift();
      line.textContent = tr("Writing " + n + " of " + all) + ": " + item.dataset.name;
      return post("/companies/" + item.dataset.item + "/generate", { language: language, use_ai: ai }).catch(function (e) { failed++; toast(item.dataset.name + ": " + e.message, "error"); }).then(function () { return next(n + 1); });
    })(1).catch(function () { hold(false); toast("The page could not be brought up to date. Reload it.", "error"); });
  }

  function editing(card, on) {
    card.querySelector("[data-edit]").hidden = !on;
    card.querySelector("[data-read]").hidden = on;
    var to = card.querySelector(on ? "textarea" : "[data-edit-open]");
    if (to) to.focus();
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("#outreach-view button");
    if (!b || busy) return;
    var card = b.closest("[data-message]"), d = b.dataset;
    if (d.write !== undefined) writeCompany();
    else if (d.writeAll !== undefined) writeAll();
    else if (d.editOpen !== undefined) editing(card, true);
    else if (d.editCancel !== undefined) { card.querySelector("[data-edit]").reset(); editing(card, false); }
    else if (d.do) {
      var path = "/messages/" + card.dataset.message + "/" + d.do, version = +card.dataset.version, title = "mt-" + card.dataset.message;
      if (d.do === "regenerate") {
        var ai = useAI(), go = function () { run(post(path, { version: version, use_ai: ai }), function (r) { return r.ai_problem ? "Written from a template. " + r.ai_problem : "Step written again"; }, title, "Writing one step"); };
        if (d.settled) ask("Replace this text?", "The step is written again and needs a new approval. The old text stays in the history.", "Write again", go); else go();
      } else run(post(path, { version: version }), d.do === "approve" ? "Approved. It stays a draft and is not sent" : "Rejected", title);
    }
  });
  document.addEventListener("submit", function (e) {
    var f = e.target;
    if (!f.closest("#outreach-view")) return;
    e.preventDefault();
    if (busy) return;
    if (f.dataset.timing) {
      var days = Array.prototype.map.call(f.querySelectorAll("input"), function (i) { return +i.value; });
      run(post("/sequences/" + f.dataset.timing + "/timing", { days: days }), "Days saved", "out-plan");
      return;
    }
    var card = f.closest("[data-message]");
    if (!card) return;
    hold(true);
    post("/messages/" + card.dataset.message + "/edit", { version: +card.dataset.version, subject: f.elements.subject ? f.elements.subject.value : null, body: f.elements.body.value }).then(function (r) {
      toast(r.changed ? "Text saved. It needs a new approval" : "Nothing was changed", r.changed ? "success" : "info");
      return reload("mt-" + card.dataset.message);
    }).catch(function (e) { toast(e.message, "error"); }).then(function () { hold(false); });  // after a refusal the typed text stays
  });
})();
