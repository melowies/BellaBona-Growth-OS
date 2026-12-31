/* Quick discovery: two small searches of the public map for a typed city, ranked by simple rules on the server. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", function () {
    Alpine.data("liveSearch", function () {
      return {
        city: "", busy: false, starting: false, error: "", summary: "", note: "", timing: "", companies: [], shown: 25, result: null, run: 0,
        ask: function (city, stage) {
          return fetch("/discovery-live", { method: "POST", credentials: "same-origin", headers: { "Accept": "application/json", "Content-Type": "application/json" }, body: JSON.stringify({ city: city, stage: stage }) })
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
          this.busy = true; this.error = this.summary = this.note = this.timing = ""; this.companies = []; this.result = null; this.shown = 25;
          this.ask(city, "near").then(function (data) {
            if (run !== self.run) return null;
            var first = seconds();
            self.show(data);
            self.timing = tr("First results after {a} seconds.", { a: first });
            if (data.mode === "saved") return null;
            self.note = tr("Widening the search to 5 km…");
            return self.ask(data.city, "wide").then(function (wide) {
              if (run !== self.run) return;
              self.merge(wide);
              self.note = "";
              self.timing = tr("First results after {a} seconds, wider list after {b} seconds.", { a: first, b: seconds() });
            }).catch(function (e) {
              self.note = tr("The wider search failed, the list shows the first 1.5 km only.") + " " + e.message;
            });
          }).catch(function (e) { self.error = e.message; }).finally(function () { if (run === self.run) self.busy = false; });
        },
        show: function (data) {
          var at = new Date(data.fetched_at), lang = document.documentElement.lang;
          var values = { n: data.companies.length, city: data.city, time: at.toLocaleTimeString(lang), date: at.toLocaleString(lang), provider: data.provider, x: data.excluded || 0 };
          this.result = data; this.companies = data.companies;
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
