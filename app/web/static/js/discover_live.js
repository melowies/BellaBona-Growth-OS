/* Quick discovery: two small searches of the public map for a typed city, ranked by simple rules on the server. */
(function () {
  "use strict";
  // The map services asked by the browser itself (off unless the page says so). The server ranks what comes back.
  function json(url, options, seconds) {
    var stop = new AbortController(), timer = setTimeout(function () { stop.abort(); }, seconds * 1000);
    return fetch(url, Object.assign({ signal: stop.signal, credentials: "omit" }, options)).then(function (r) {
      if (!r.ok) throw new Error(String(r.status));
      return r.json();
    }).finally(function () { clearTimeout(timer); });
  }
  function place(type, id, lat, lon, key, value, t) {
    var cut = function (v, n) { return String(v || "").slice(0, n); };
    return { type: type, id: id, name: cut(t.name, 120), key: key, value: cut(value, 40).toLowerCase().replace(/[^a-z0-9_;:-]/g, ""), lat: lat, lon: lon,
      street: cut(t.street, 80), housenumber: cut(t.housenumber, 12), postcode: cut(t.postcode, 10), website: cut(t.website, 200) };
  }
  function fromOverpass(plan) {
    return json(plan.overpass.url, { method: "POST", body: new URLSearchParams({ data: plan.overpass.query }) }, 14).then(function (data) {
      if (!data.elements || (!data.elements.length && data.remark)) throw new Error("empty");
      return data.elements.filter(function (e) { return e.tags && e.tags.name; }).map(function (e) {
        var t = e.tags, at = e.center || e, key = t.office ? "office" : "man_made";
        return place(e.type, e.id, at.lat, at.lon, key, t[key], { name: t.name, street: t["addr:street"], housenumber: t["addr:housenumber"], postcode: t["addr:postcode"], website: t.website || t["contact:website"] });
      });
    });
  }
  function fromPhoton(plan) {
    // One request after the other: the public service is shared and blocks bursts.
    var asked = plan.photon.queries.reduce(function (before, params) {
      return before.then(function (lists) {
        return json(plan.photon.url + "?" + new URLSearchParams(params), {}, 7).then(function (d) { lists.push(d.features || []); return lists; });
      });
    }, Promise.resolve([]));
    return asked.then(function (lists) {
      var seen = {}, kinds = { N: "node", W: "way", R: "relation" };
      return [].concat.apply([], lists).filter(function (f) {
        var p = f.properties, k = p.osm_type + p.osm_id;
        if (!p.name || !kinds[p.osm_type] || seen[k] || (p.osm_key !== "office" && p.osm_key !== "man_made")) return false;
        seen[k] = true; return true;
      }).map(function (f) {
        var p = f.properties;
        return place(kinds[p.osm_type], p.osm_id, f.geometry.coordinates[1], f.geometry.coordinates[0], p.osm_key, p.osm_value, p);
      });
    });
  }

  document.addEventListener("alpine:init", function () {
    Alpine.data("liveSearch", function () {
      return {
        city: "", direct: false, busy: false, starting: false, error: "", summary: "", source: "", note: "", timing: "", companies: [], shown: 25, result: null, run: 0, clock: 0,
        ask: function (city, stage) {
          var self = this;
          // Once the services did not answer this browser, the second stage does not wait for them again.
          if (!this.$root.hasAttribute("data-browser-map") || this.direct) return this.send("/discovery-live", { city: city, stage: stage });
          // First the browser itself; if neither map service answers it, the server's other sources and saved copies.
          return this.send("/discovery-live-plan", { city: city, stage: stage }).then(function (plan) {
            return fromOverpass(plan).then(function (found) { return { source: "overpass", places: found }; })
              .catch(function () { return fromPhoton(plan).then(function (found) { return { source: "photon", places: found }; }); })
              .then(function (got) { return self.send("/discovery-live-rank", { city: plan.city, stage: stage, source: got.source, places: got.places.slice(0, 250) }); })
              .catch(function () { self.direct = true; return self.send("/discovery-live", { city: plan.city, stage: stage }); });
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
          this.busy = true; this.error = this.summary = this.source = this.note = this.timing = ""; this.companies = []; this.result = null; this.shown = 25;
          this.direct = false; this.note = tr("Asking the map service…");
          clearInterval(this.clock);
          this.clock = setInterval(function () { if (run === self.run) self.timing = tr("Searching for {s} seconds…", { s: Math.round((performance.now() - started) / 1000) }); }, 1000);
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
          var values = { n: data.companies.length, city: data.city, time: at.toLocaleTimeString(lang), date: at.toLocaleString(lang), provider: data.provider, x: data.excluded || 0 };
          this.result = data; this.companies = data.companies;
          values.how = tr(data.mode === "saved" ? "saved copy" : data.cached ? "held from a request of the last ten minutes" : "live");
          this.source = tr("Source: {provider} · {how} · {date} · {n} companies", values);
          if (data.mode === "saved") this.summary = tr("SAVED COPY, NOT LIVE: no map service answered just now. {n} places in {city}, saved on {date} from {provider}.", values);
          else this.summary = tr(data.cached ? "LIVE, held answer from {time}: {n} companies in {city}; {x} entries left out by the exclusion rules." : "LIVE, asked at {time}: {n} companies in {city}; {x} entries left out by the exclusion rules.", values);
        },
        merge: function (wide) {
          var seen = {}, all = this.companies.concat(wide.companies).filter(function (c) { if (seen[c.source]) return false; seen[c.source] = true; return true; });
          all.sort(function (a, b) { return b.score - a.score || (a.distance_km == null ? 99 : a.distance_km) - (b.distance_km == null ? 99 : b.distance_km) || a.name.localeCompare(b.name); });
          this.show(Object.assign({}, wide, { companies: all }));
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
        download: function () {
          var r = this.result, mode = r.mode === "saved" ? "saved copy, not live" : "live";
          // A cell that starts with = + - @ would run as a formula in a spreadsheet.
          function cell(v) { var s = String(v == null ? "" : v); if (/^[=+\-@\t\r]/.test(s)) s = "'" + s; return '"' + s.replace(/"/g, '""') + '"'; }
          var rows = [["rank", "name", "preliminary_score", "reasons", "address", "website", "distance_km", "source", "city", "data_mode", "provider", "fetched_at", "headcount", "canteen", "verified"]];
          this.companies.forEach(function (c, i) { rows.push([i + 1, c.name, c.score, c.reasons.join("; "), c.address, c.website, c.distance_km, c.source, r.city, mode, r.provider, r.fetched_at, "unknown", "unknown", "no"]); });
          var link = document.createElement("a");
          link.href = URL.createObjectURL(new Blob(["\ufeff" + rows.map(function (row) { return row.map(cell).join(","); }).join("\r\n")], { type: "text/csv;charset=utf-8" }));
          link.download = "quick-discovery-" + r.city + "-" + (r.mode === "saved" ? "saved" : "live") + ".csv";
          document.body.appendChild(link); link.click(); link.remove();
          setTimeout(function () { URL.revokeObjectURL(link.href); }, 1000);
        }
      };
    });
  });
})();
