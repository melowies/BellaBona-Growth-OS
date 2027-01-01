/* Quick discovery: two small searches of the public map for a typed city, ranked by simple rules on the server. */
(function () {
  "use strict";
  // The map services asked by the browser itself (off unless the page says so). The server ranks what comes back.
  function json(url, options, seconds) {
    var stop = new AbortController(), timer = setTimeout(function () { stop.abort(); }, seconds * 1000);
    return fetch(url, Object.assign({ signal: stop.signal, credentials: "omit" }, options)).then(function (r) {
      if (!r.ok) throw Object.assign(new Error(String(r.status)), { status: r.status });
      return r.json();
    }).finally(function () { clearTimeout(timer); });
  }
  function place(type, id, lat, lon, key, value, t) {
    var cut = function (v, n) { return String(v || "").slice(0, n); };
    var sent = { type: type, id: id, name: cut(t.name, 120), key: key, value: cut(value, 40).toLowerCase().replace(/[^a-z0-9_;:-]/g, ""), lat: lat, lon: lon,
      street: cut(t.street, 80), housenumber: cut(t.housenumber, 12), postcode: cut(t.postcode, 10), website: cut(t.website, 200), country: /^[A-Za-z]{2}$/.test(t.country || "") ? t.country : "" };
    // Empty fields are left out: a large town stays a small request.
    Object.keys(sent).forEach(function (k) { if (sent[k] === "") delete sent[k]; });
    return sent;
  }
  // A counted text has a wording of its own for exactly one.
  function counted(n, one, many) { return tr(n === 1 ? one : many, { n: n }); }
  function wait(ms) { return new Promise(function (done) { setTimeout(done, ms); }); }
  function fromOverpass(plan, seconds) {
    return json(plan.overpass.url, { method: "POST", body: new URLSearchParams({ data: plan.overpass.query }) }, seconds).then(function (data) {
      if (!data.elements || (!data.elements.length && data.remark)) throw new Error("empty");
      var found = data.elements.filter(function (e) { return e.tags && e.tags.name; }).map(function (e) {
        var t = e.tags, at = e.center || e, key = t.office ? "office" : "man_made";
        return place(e.type, e.id, at.lat, at.lon, key, t[key], { name: t.name, street: t["addr:street"], housenumber: t["addr:housenumber"], postcode: t["addr:postcode"], website: t.website || t["contact:website"], country: t["addr:country"] });
      });
      return { source: "overpass", places: found, capped: data.elements.length >= plan.overpass.limit };
    });
  }
  function fromPhoton(plan) {
    // One request after the other: the public service is shared and blocks bursts.
    var asked = plan.photon.queries.reduce(function (before, params) {
      return before.then(function (lists) {
        return json(plan.photon.url + "?" + new URLSearchParams(params), {}, 7).then(function (d) { lists.push(d.features || []); return lists; })
          // What already arrived is kept: only a first request without an answer counts as no answer.
          .catch(function (e) { if (!lists.length) throw e; return lists; });
      });
    }, Promise.resolve([]));
    return asked.then(function (lists) {
      var seen = {}, kinds = { N: "node", W: "way", R: "relation" };
      return { source: "photon", places: [].concat.apply([], lists).filter(function (f) {
        var p = f.properties, k = p.osm_type + p.osm_id;
        if (!p.name || !kinds[p.osm_type] || seen[k] || (p.osm_key !== "office" && p.osm_key !== "man_made")) return false;
        seen[k] = true; return true;
      }).map(function (f) {
        var p = f.properties;
        return place(kinds[p.osm_type], p.osm_id, f.geometry.coordinates[1], f.geometry.coordinates[0], p.osm_key, p.osm_value,
          { name: p.name, street: p.street, housenumber: p.housenumber, postcode: p.postcode, country: p.countrycode });
      }) };
    });
  }
  // The map services as the visitor's browser reaches them. The first list does not wait for a busy service: the server's
  // sources answer it. The wider search asks again after the pause the service asks for, then the second service.
  function fromMap(plan, stage, search) {
    if (stage === "near") return fromOverpass(plan, 8);
    return fromOverpass(plan, 25)
      .catch(function (e) { if (e.status !== 429 && e.status !== 504) throw e; return wait(11000).then(function () { return fromOverpass(plan, 25); }); })
      .catch(function (e) {
        if (search.noPhoton) throw e;
        return fromPhoton(plan).catch(function (refused) { search.noPhoton = true; throw refused; });
      });
  }

  var FIELDS = { employee_count: "Employees", decision_maker: "Contact role", location: "Location", site_list: "Sites", legal_name: "Registered name", company_status: "Company status",
    work_type: "Way of working", meals: "Meals", benefit: "Benefit", hiring: "Vacancy", buying_signal: "Buying signal", industry: "Industry", site_headcount: "Site headcount" };

  // A cell that starts with = + - @ would run as a formula in a spreadsheet.
  function cell(v) { var s = String(v == null ? "" : v); if (/^[=+\-@\t\r]/.test(s)) s = "'" + s; return '"' + s.replace(/"/g, '""') + '"'; }
  function saveCsv(name, rows) {
    var link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob(["\ufeff" + rows.map(function (row) { return row.map(cell).join(","); }).join("\r\n")], { type: "text/csv;charset=utf-8" }));
    link.download = name;
    document.body.appendChild(link); link.click(); link.remove();
    setTimeout(function () { URL.revokeObjectURL(link.href); }, 1000);
  }
  var MOST = 5; // companies in one go: what one visitor may have read in an hour
  var BUSY = "Another company is being researched. Try again in half a minute.";
  var HOW = { ai: "ai", ai_partial: "ai_partial", rules: "rules" };

  document.addEventListener("alpine:init", function () {
    Alpine.data("liveSearch", function () {
      return {
        city: "", cross_border: false, noPhoton: false, busy: false, starting: false, error: "", summary: "", source: "", note: "", timing: "", companies: [], shown: 25, result: null, run: 0, clock: 0, researching: "", found: {}, picked: {}, asked: [], waiting: 0, done: 0, total: 0, queue: 0, left: null, persona: {},
        within: "", industry: "",
        get industries() { return this.companies.map(function (c) { return c.industry; }).filter(function (v, i, all) { return v && all.indexOf(v) === i; }).sort(); },
        /* An entry without a distance cannot be said to lie within one. */
        get fitting() {
          var self = this;
          return this.companies.filter(function (c) { return (!self.within || (c.distance_km != null && c.distance_km <= +self.within)) && (!self.industry || c.industry === self.industry); });
        },
        ask: function (city, stage) {
          var self = this, body = { city: city, stage: stage, cross_border: this.cross_border };
          if (!this.$root.hasAttribute("data-browser-map")) return this.send("/discovery-live", body);
          // First the browser itself; if no map service answers it, the server's other sources and saved copies.
          return this.send("/discovery-live-plan", body).then(function (plan) {
            body.city = plan.city;
            return fromMap(plan, stage, self)
              .then(function (got) {
                return self.send("/discovery-live-rank", Object.assign({}, body, { source: got.source, capped: !!got.capped, places: got.places.slice(0, 800) }));
              })
              .catch(function (e) { return self.send("/discovery-live", Object.assign({ map_busy: e.status === 429 || e.status === 504 }, body)); });
          });
        },
        send: function (url, body) {
          return fetch(url, { method: "POST", credentials: "same-origin", headers: { "Accept": "application/json", "Content-Type": "application/json" }, body: JSON.stringify(body) })
            .catch(function () { throw new Error(tr("The application does not answer. Check that it is running.")); })
            .then(function (r) {
              return r.json().catch(function () { return {}; }).then(function (data) {
                if (r.ok) return data;
                var text = tr(typeof data.detail === "string" ? data.detail : "Something in the form is not valid. Check the numbers.");
                if (data.suggestions && data.suggestions.length) text += " " + tr("Did you mean: {names}?", { names: data.suggestions.join(", ") });
                throw new Error(text);
              });
            });
        },
        search: function () {
          var self = this, run = ++this.run, started = performance.now(), city = this.city.trim();
          var seconds = function () { return ((performance.now() - started) / 1000).toFixed(1); };
          this.busy = true; this.error = this.summary = this.source = this.note = this.timing = ""; this.companies = []; this.result = null; this.shown = 25; this.within = this.industry = "";
          this.stopResearch(); this.found = {}; this.picked = {}; this.asked = []; this.persona = {};
          this.noPhoton = false; this.note = tr("Asking the map service…");
          clearInterval(this.clock);
          this.clock = setInterval(function () { if (run === self.run) self.timing = counted(Math.round((performance.now() - started) / 1000), "Searching for 1 second…", "Searching for {n} seconds…"); }, 1000);
          this.ask(city, "near").then(function (data) {
            if (run !== self.run) return null;
            var first = seconds();
            clearInterval(self.clock); self.note = "";
            self.show(data);
            self.timing = tr("First results after {a} seconds.", { a: first });
            if (data.mode === "saved") return null;
            self.note = tr("Widening the search to 5 km…");
            // The public service limits how often it is asked: one more try after a pause, then say so.
            var wider = self.ask(data.city, "wide").catch(function () {
              return new Promise(function (done) { setTimeout(done, 12000); }).then(function () {
                if (run !== self.run) return { companies: [] };
                return self.ask(data.city, "wide");
              });
            });
            return wider.then(function (wide) {
              if (run !== self.run) return;
              self.merge(wide);
              self.note = "";
              self.timing = tr("First results after {a} seconds, wider list after {b} seconds.", { a: first, b: seconds() });
            }).catch(function (e) {
              self.note = tr("The wider search failed, the list shows the first 1.5 km only.") + " " + e.message;
            });
          }).catch(function (e) { self.error = e.message; self.note = self.timing = ""; })
            .finally(function () { if (run === self.run) { clearInterval(self.clock); self.busy = false; } });
        },
        show: function (data) {
          var at = new Date(data.fetched_at), lang = document.documentElement.lang;
          var found = data.companies.length, abroad = data.abroad || 0;
          var values = { city: data.city, time: at.toLocaleTimeString(lang), date: at.toLocaleString(lang), provider: data.provider,
            companies: counted(found, "1 company", "{n} companies"), places: counted(found, "1 place", "{n} places"), entries: counted(data.excluded || 0, "1 entry", "{n} entries") };
          this.result = data; this.companies = data.companies;
          values.how = tr(data.mode === "saved" ? "saved copy" : data.cached ? "held from a request of the last ten minutes" : "live");
          this.source = tr("Source: {provider} · {how} · {date} · {companies}", values);
          if (data.mode === "saved") this.summary = tr("SAVED COPY, NOT LIVE: no map service answered just now. {places} in {city}, saved on {date} from {provider}.", values);
          else this.summary = tr(data.cached ? "LIVE, held answer from {time}: {companies} in {city}; {entries} left out by the exclusion rules." : "LIVE, asked at {time}: {companies} in {city}; {entries} left out by the exclusion rules.", values);
          if (abroad) this.summary += " " + counted(abroad, "1 entry across the border left out.", "{n} entries across the border left out.");
          if (data.capped) this.summary += " " + tr("The map service cut its answer off: there are more entries than shown.");
        },
        merge: function (wide) {
          // One row per company, also when two searches or two sources list it: the wider answer first, gaps filled from the other.
          var first = this.result, seen = {}, all = [];
          wide.companies.concat(this.companies).forEach(function (c) {
            var key = c.key || c.source, held = seen[key];
            if (!held) { seen[key] = Object.assign({}, c); all.push(key); return; }
            // The entry that states more (higher score) stays; the other one only fills what it lacks.
            var best = c.score > held.score ? Object.assign({}, c) : held, other = best === held ? c : held;
            ["address", "website", "distance_km"].forEach(function (f) { if (best[f] == null || best[f] === "") best[f] = other[f]; });
            seen[key] = best;
          });
          all = all.map(function (key) { return seen[key]; });
          all.sort(function (a, b) { return b.score - a.score || (a.distance_km == null ? 99 : a.distance_km) - (b.distance_km == null ? 99 : b.distance_km) || a.name.localeCompare(b.name); });
          var sources = [first && first.provider, wide.provider].filter(function (p, i, list) { return p && list.indexOf(p) === i; });
          this.show(Object.assign({}, wide, { companies: all, provider: sources.join(" + "), capped: wide.capped,
            excluded: Math.max(wide.excluded || 0, (first && first.excluded) || 0), abroad: Math.max(wide.abroad || 0, (first && first.abroad) || 0) }));
        },
        deepResearch: function () {
          var self = this, headers = { "Accept": "application/json", "Content-Type": "application/json" };
          var send = function (url, body) {
            return fetch(url, { method: "POST", credentials: "same-origin", headers: headers, body: JSON.stringify(body) }).then(function (r) {
              return r.json().catch(function () { return {}; }).then(function (data) {
                if (r.ok) return data;
                throw new Error(tr(typeof data.detail === "string" ? data.detail : data.error && data.error.message ? data.error.message : "Something in the form is not valid. Check the numbers."));
              });
            });
          };
          this.starting = true; this.error = "";
          send("/api/v1/discovery/cities", { name: this.result.city }).then(function (found) {
            return send("/api/v1/research/city", { city: found.key, count: 10, search: true });
          }).then(function () { location.assign("/research"); }).catch(function (e) { self.error = e.message; }).finally(function () { self.starting = false; });
        },
        selected: function () { var self = this; return this.fitting.filter(function (c) { return self.picked[c.source] && c.website; }); },
        pick: function (n) {
          var self = this;
          this.picked = {};
          this.fitting.filter(function (c) { return c.website; }).slice(0, n).forEach(function (c) { self.picked[c.source] = true; });
          this.shown = Math.max(this.shown, 25);
        },
        stopResearch: function () { this.queue = 0; this.researching = ""; clearTimeout(this.waiting); },
        // One company after the other, so each result appears as soon as it is there and the server reads one at a time.
        researchSelected: function (list) {
          var self = this, todo = (list || this.selected()).slice(0, MOST), queue = this.queue = Date.now();
          var city = this.result.city, retries = 0;
          this.total = todo.length; this.done = 0;
          var next = function () {
            if (queue !== self.queue) return;
            var c = todo[self.done];
            if (!c) { self.stopResearch(); return; }
            var key = c.source, started = performance.now();
            self.researching = key; delete self.found[key];
            if (self.asked.indexOf(key) < 0) self.asked.push(key);
            self.send("/city-research-live", { city: city, name: c.name, website: c.website, industry: c.industry_key || "unknown" })
              .then(function (data) {
                if (queue !== self.queue) return;
                data.seconds = ((performance.now() - started) / 1000).toFixed(1); data.at = new Date().toISOString();
                self.found[key] = data; self.left = data.left; self.persona[key] = data.drafts ? data.drafts.suggested : "";
              })
              .catch(function (e) {
                if (queue !== self.queue) return;
                // Another visitor's company is being read: wait and ask again.
                if (e.message === tr(BUSY) && retries < 12) { retries += 1; self.waiting = setTimeout(next, 5000); return "again"; }
                self.found[key] = { error: e.message };
              })
              .then(function (state) { if (queue !== self.queue || state === "again") return; retries = 0; self.done += 1; next(); });
          };
          next();
        },
        company: function (key) { return this.companies.filter(function (c) { return c.source === key; })[0] || { source: key, name: "" }; },
        // The companies of this list that were read, most points first. A company without a readable page has no place.
        ranked: function () {
          var self = this;
          return this.asked.filter(function (k) { return self.found[k] && self.found[k].facts && self.found[k].pages.length; })
            .map(function (k) { return { company: self.company(k), r: self.found[k] }; })
            .sort(function (a, b) { return b.r.score.total - a.r.score.total || b.r.score.possible - a.r.score.possible || a.company.name.localeCompare(b.company.name); });
        },
        unread: function () {
          var self = this;
          return this.asked.filter(function (k) { return self.found[k] && self.found[k].facts && !self.found[k].pages.length; }).map(function (k) { return self.company(k).name; });
        },
        readBy: function (mode) { return tr({ ai: "Rules and AI model", ai_partial: "Rules and AI model, in part", rules: "Rules only" }[HOW[mode]]); },
        factBy: function (by) { return tr({ ai: "Read by the AI model", both: "Read by rules and the AI model", rules: "Read by fixed rules" }[by]); },
        drafts: function (key) {
          var d = this.found[key] && this.found[key].drafts, chosen = this.persona[key];
          return d ? d.personas.filter(function (p) { return p.key === chosen; })[0] || d.personas[0] : null;
        },
        downloadResearch: function () {
          var city = this.result.city;
          var rows = [["rank", "company", "city", "website", "points", "points_possible", "read_mode", "pages_read", "fact", "value", "fact_read_by", "confidence", "state", "quotation", "source_url", "researched_at", "confirmed_by_person"]];
          this.ranked().forEach(function (row, i) {
            var r = row.r, head = [i + 1, row.company.name, city, row.company.website, r.score.total, r.score.possible, r.mode, r.pages.length];
            (r.facts.length ? r.facts : [null]).forEach(function (f) {
              var e = f && f.evidence[0];
              rows.push(head.concat(f ? [f.field, f.value, f.by, f.confidence, f.state, e && e.quotation, e && e.url] : ["", "", "", "", "", "", ""], [r.at, "no"]));
            });
          });
          saveCsv("city-research-" + city + ".csv", rows);
        },
        downloadDrafts: function () {
          var self = this, city = this.result.city;
          var rows = [["company", "city", "persona", "channel", "step", "day", "subject", "text", "status"]];
          this.ranked().forEach(function (row) {
            var p = self.drafts(row.company.source);
            if (p) p.messages.forEach(function (m) { rows.push([row.company.name, city, p.label, m.channel, m.step, m.day, m.subject, m.body, "draft, not sent, facts not confirmed"]); });
          });
          saveCsv("outreach-drafts-" + city + ".csv", rows);
        },
        fieldName: function (field) { return tr(FIELDS[field] || field.replace(/_/g, " ")); },
        named: function (text) { return String(text).split("[name hidden]").join(tr("[name hidden]")); },
        howRead: function (r) {
          if (!r.pages.length) return tr("The website could not be read. Nothing was found or invented.");
          var how = { ai: "Read by rules and an AI model, every statement checked against the page.", ai_partial: "Read by rules and an AI model. The model did not answer every question.", rules: "AI capacity is not available: read by fixed rules only, so less may be found." };
          return tr(how[r.mode]) + " " + tr("Pages read: {n}.", { n: r.pages.length });
        },
        download: function () {
          var r = this.result, mode = r.mode === "saved" ? "saved copy, not live" : "live";
          var rows = [["rank", "name", "preliminary_score", "reasons", "address", "website", "distance_km", "source", "city", "data_mode", "provider", "fetched_at", "headcount", "canteen", "verified"]];
          this.fitting.forEach(function (c, i) { rows.push([i + 1, c.name, c.score, c.reasons.join("; "), c.address, c.website, c.distance_km, c.source, r.city, mode, r.provider, r.fetched_at, "unknown", "unknown", "no"]); });
          saveCsv("quick-discovery-" + r.city + "-" + (r.mode === "saved" ? "saved" : "live") + ".csv", rows);
        }
      };
    });
  });
})();
