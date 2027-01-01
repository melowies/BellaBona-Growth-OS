/* Discover page controller. Plain JS on top of Alpine; talks to /api/v1/discovery.
   Every number shown comes from the server's discovery run; nothing here simulates progress. */
(function () {
  "use strict";

  var API = "/api/v1/discovery";
  var STATUS_COLORS = { new: "#C2185B", needs_review: "#E8A317", icp_match: "#5B8C2A", excluded: "#9A8F94" };
  var STATUS_NAMES = {
    queued: "Queued", running: "Running", pausing: "Pausing", paused: "Paused", cancelling: "Cancelling",
    cancelled: "Cancelled", completed: "Completed", completed_with_errors: "Completed with errors",
    failed: "Failed", interrupted: "Interrupted", idle: "No run"
  };
  var PROV_STATUS = { succeeded: "Completed", partial: "Partial", failed: "Failed", disabled: "Not enabled", skipped: "Skipped", running: "Running", pending: "Pending", cancelled: "Cancelled" };
  var PHASE_ORDER = { resolving_location: 0, querying_sources: 0, collecting_candidates: 0, checking_boundaries: 1,
    removing_duplicates: 2, saving_companies: 3, verifying_websites: 4, completed: 5, cancelled: 5 };

  function api(path, opts) {
    opts = opts || {};
    var init = { method: opts.method || "GET", headers: { "Accept": "application/json" }, credentials: "same-origin" };
    if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
    return fetch(API + path, init).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) { var e = new Error(typeof data.detail === "string" ? data.detail : "Request failed (" + r.status + ")"); e.status = r.status; throw e; }
        return data;
      });
    });
  }

  function pinIcon(status) {
    var c = STATUS_COLORS[status] || STATUS_COLORS.new;
    var svg = '<svg width="28" height="36" viewBox="0 0 28 36" xmlns="http://www.w3.org/2000/svg"><path d="M14 1C7 1 1.5 6.4 1.5 13.2 1.5 22.5 14 35 14 35S26.5 22.5 26.5 13.2C26.5 6.4 21 1 14 1Z" fill="' + c + '" stroke="#fff" stroke-width="2"/><circle cx="14" cy="13" r="4.6" fill="#fff"/></svg>';
    return L.divIcon({ className: "d-pin", html: svg, iconSize: [28, 36], iconAnchor: [14, 34], popupAnchor: [0, -30] });
  }

  window.discoverPage = function () {
    return Object.assign({
      boot: {}, cities: [], groups: [], defaults: {},
      cityKey: "", customCity: false, customCityName: "", addingCity: false, lastCityKey: "",
      form: { radius: 25, minEmployees: 50, target: 50, industries: [], stopAtTarget: false },
      showExcluded: false, filtersOpen: false, indOpen: false, formError: "",
      campaignId: null, campaignName: "", stats: null, run: null, events: [], lastSeq: 0, poll: null,
      starting: false, loading: false,
      view: "map", map: null, cluster: null, circle: null, markers: {}, tilesFailed: false, tileOk: 0, tileErr: 0,
      markerCount: 0, withoutCoords: 0, mapItems: [], center: null,
      selected: new Set(), activeId: null, history: [], historyOpen: false, historyLoading: false,
      _lastSaved: -1, _statsAt: 0, _lastRefresh: 0, _t0: 0,

      // ------------------------------------------------------------ lifecycle
      init: function () {
        var self = this;
        try { this.boot = JSON.parse(document.getElementById("discover-boot").textContent); } catch (e) { this.boot = {}; }
        this.cities = this.boot.cities || [];
        this.groups = this.boot.industry_groups || [];
        this.defaults = this.boot.defaults || {};
        this.form.radius = this.defaults.radius_km || 25;
        this.form.minEmployees = this.defaults.min_onsite_employees != null ? this.defaults.min_onsite_employees : 50;
        this.form.target = this.defaults.target_companies || 50;
        this.form.industries = this.defaultIndustries();
        this.cityKey = this.boot.selected_city || (this.cities[0] && this.cities[0].key) || "";
        this.lastCityKey = this.cityKey;
        this.labels = this.boot.labels || {};
        this.readUrl();
        var wait = function () {
          if (window.L && L.markerClusterGroup) { self.buildMap(); self.loadCity(self.cityKey); }
          else if (self._tries++ < 60) { setTimeout(wait, 100); }
          else { self.tilesFailed = true; self.view = "list"; self.loadCity(self.cityKey); }
        };
        this._tries = 0;
        wait();
        window.addEventListener("beforeunload", function () { if (self.poll) clearTimeout(self.poll); });
      },
      /* "Refresh data" replaces the page markup: the old controller must stop polling and leave the address alone. */
      destroy: function () { this.stopPolling(); this._cityCtx = (this._cityCtx || 0) + 1; this._listCtx++; },

      defaultIndustries: function () { return this.groups.filter(function (g) { return g.priority; }).map(function (g) { return g.key; }); },
      industryLabel: function () {
        var n = this.form.industries.length, pri = this.defaultIndustries();
        if (n === 0) return tr("None selected");
        if (n === pri.length && pri.every(function (k) { return this.form.industries.indexOf(k) >= 0; }, this)) return tr("All {n}", { n: n });
        if (n === 1) { var g = this.groups.filter(function (x) { return x.key === this.form.industries[0]; }, this)[0]; return g ? g.label : "1 selected"; }
        return tr(n + " selected");
      },
      get busy() { return this.runActive; },
      get runActive() { return !!(this.run && ["queued", "running", "pausing", "paused", "cancelling"].indexOf(this.run.status) >= 0); },
      currentCity: function () { return this.cities.filter(function (c) { return c.key === this.cityKey; }, this)[0] || null; },

      // ------------------------------------------------------------ city handling
      onCityChange: function (ev) {
        if (this.cityKey === "__other__") { this.customCity = true; this.cityKey = this.lastCityKey; this.$nextTick(function () { var el = document.querySelector(".d-custom-city input"); if (el) el.focus(); }); return; }
        this.customCity = false;
        this.lastCityKey = this.cityKey;
        var c = this.currentCity();
        if (c) this.form.radius = c.default_radius_km || this.defaults.radius_km || 25;
        this.loadCity(this.cityKey, true);
      },
      addCity: function () {
        var self = this, name = this.customCityName.trim();
        if (name.length < 2) return;
        this.addingCity = true; this.formError = "";
        api("/cities", { method: "POST", body: { name: name } }).then(function (c) {
          if (!self.cities.some(function (x) { return x.key === c.key; })) self.cities.push(c);
          self.cityKey = c.key; self.lastCityKey = c.key; self.customCity = false; self.customCityName = "";
          self.form.radius = c.default_radius_km || 25;
          self.loadCity(c.key, true);
          Alpine.store("toast").push(c.name + " added. No code changes were needed.", "success");
        }).catch(function (e) { self.formError = e.message; }).finally(function () { self.addingCity = false; });
      },
      // openRun: show this earlier run instead of the city's latest one.
      loadCity: function (key, resetTable, openRun) {
        var self = this, ctx = this._cityCtx = (this._cityCtx || 0) + 1;
        var stale = function () { return ctx !== self._cityCtx; };
        this.stopPolling();
        this.loading = true; this.formError = "";
        // Filters and sorting carry over to another city; its list starts at page 1.
        this._listCtx++; this.table.loading = true;
        if (resetTable) { this.table.page = 1; this.selected = new Set(); }
        this.writeUrl();
        return api("/state?city=" + encodeURIComponent(key)).then(function (s) {
          if (stale()) return;
          self.center = [s.city.latitude, s.city.longitude];
          self.campaignId = s.campaign ? s.campaign.id : null;
          self.campaignName = s.campaign ? s.campaign.name : "";
          if (s.campaign) { document.cookie = "bb_campaign=" + s.campaign.id + "; path=/; max-age=31536000; samesite=lax"; }
          var shown = openRun || s.run;
          self.run = shown; self.stats = s.stats || null; self.events = []; self.lastSeq = 0; self._lastSaved = -1;
          if (shown && shown.criteria) self.applyCriteria(shown.criteria);
          self.drawRadius();
          return Promise.all([self.loadCompanies(), self.loadMap()]);
        }).then(function () {
          if (stale()) return;
          self.fitResults();
          if (self.run) { self.pollRun(true); }
        }).catch(function (e) { if (!stale()) self.formError = e.message; }).finally(function () { if (!stale()) { self.loading = false; self.table.loading = false; } });
      },
      applyCriteria: function (c) {
        if (c.radius_km) this.form.radius = c.radius_km;
        if (c.min_employees != null) this.form.minEmployees = c.min_employees;
        if (c.target) this.form.target = c.target;
        if (c.industries && c.industries.length) this.form.industries = c.industries.slice();
        else this.form.industries = this.defaultIndustries();
        this.form.stopAtTarget = !!c.stop_at_target;
      },

      // ------------------------------------------------------------ run control
      primaryLabel: function () {
        if (!this.run || !this.runActive) return tr("Start search");
        if (this.run.status === "paused") return tr("Resume search");
        if (this.run.status === "pausing") return tr("Pausing…");
        if (this.run.status === "cancelling") return tr("Cancelling…");
        return tr("Pause search");
      },
      primaryAction: function () {
        if (this.runActive) { return this.run.status === "paused" ? this.resumeRun() : this.pauseRun(); }
        return this.startSearch();
      },
      startSearch: function () {
        var self = this;
        this.formError = "";
        if (!this.form.industries.length) { this.formError = tr("Select at least one industry."); return; }
        this.starting = true;
        return api("/runs", { method: "POST", body: {
          city: this.cityKey, radius_km: this.form.radius, min_employees: this.form.minEmployees,
          industries: this.form.industries, target: this.form.target, stop_at_target: this.form.stopAtTarget
        } }).then(function (run) {
          self.run = run; self.events = []; self.lastSeq = 0; self._lastSaved = -1; self.campaignId = run.campaign_id;
          self.center = [run.center.lat, run.center.lon]; self.drawRadius();
          self.pollRun(true);
          return self.refreshCityMeta();
        }).catch(function (e) { self.formError = e.message; }).finally(function () { self.starting = false; });
      },
      refreshCityMeta: function () {
        var self = this;
        return api("/state?city=" + encodeURIComponent(this.cityKey)).then(function (s) { self.campaignName = s.campaign ? s.campaign.name : ""; });
      },
      pauseRun: function () { return this.control("pause"); },
      resumeRun: function () { return this.control("resume"); },
      cancelRun: function () {
        var self = this;
        Alpine.store("confirm").ask({ title: "Cancel this search?", body: "Companies saved so far are kept. The run stops and can be repeated later.", confirmLabel: "Cancel search",
          onConfirm: function () { self.control("cancel"); } });
      },
      retryFailed: function () { return this.control("retry-failed"); },
      continueDeferred: function () { return this.control("retry-failed?include_deferred=true"); },
      control: function (action) {
        var self = this;
        if (!this.run) return;
        return api("/runs/" + this.run.id + "/" + action, { method: "POST" }).then(function () { self.pollRun(true); })
          .catch(function (e) { Alpine.store("toast").push(e.message, "error"); });
      },
      stopPolling: function () {
        if (this.poll) { clearTimeout(this.poll); this.poll = null; }
        this._pollCtx = (this._pollCtx || 0) + 1;
        return this._pollCtx;
      },
      // Only the newest poll may write: a late reply for another run, or a second reply
      // carrying the same events, is dropped.
      pollRun: function (now) {
        var self = this, ctx = this.stopPolling();
        var go = function () {
          if (!self.run || ctx !== self._pollCtx) return;
          api("/runs/" + self.run.id + "?after=" + self.lastSeq).then(function (d) {
            if (ctx !== self._pollCtx) return;
            var wasActive = self.runActive;
            self.events = self.events.concat(d.events || []).slice(-200);
            self.lastSeq = d.last_seq || self.lastSeq;
            delete d.events;
            self.run = d;
            self.$nextTick(function () { var el = self.$refs.log; if (el) el.scrollTop = el.scrollHeight; });
            var saved = ((d.counters && d.counters.inserted) || 0) + ((d.counters && d.counters.updated) || 0);
            var due = Date.now() - self._lastRefresh > 2500;
            if ((saved !== self._lastSaved && due) || (wasActive && !self.runActive)) {
              self._lastSaved = saved; self._lastRefresh = Date.now();
              self.loadMap(); self.loadCompanies(); self.loadStats();
            }
            if (wasActive && !self.runActive) {
              self.fitResults();
              var o = self.outcome();
              Alpine.store("toast").push(o.message, o.type, o.title);
            }
            if (self.runActive) self.poll = setTimeout(go, 1000);
          }).catch(function () { if (ctx === self._pollCtx) self.poll = setTimeout(go, 3000); });
        };
        if (now) go(); else this.poll = setTimeout(go, 1000);
      },

      // ------------------------------------------------------------ activity panel
      fmt: function (v) { return (v || 0).toLocaleString(window.bbLocale); },
      n: function (k) { var v = this.run && this.run.counters ? this.run.counters[k] : 0; return this.fmt(v); },
      loadStats: function () {
        var self = this;
        if (!this.campaignId) { this.stats = null; return Promise.resolve(); }
        return api("/campaigns/" + this.campaignId + "/stats").then(function (st) { self.stats = st; }).catch(function () {});
      },
      discoveryCount: function () { return this.stats ? this.stats.discovery.candidates : 0; },
      needsResearch: function () { return this.stats ? this.stats.discovery.needs_research : 0; },
      verifiedLocations: function () { return this.stats ? this.stats.discovery.with_verified_location : 0; },
      discoveryTarget: function () { return this.run ? (this.run.target || this.form.target) : this.form.target; },
      discoveryPercent: function () { var t = this.discoveryTarget(); return t ? Math.min(100, Math.round(this.discoveryCount() / t * 100)) : 0; },
      discoveryReached: function () { return this.discoveryCount() >= this.discoveryTarget() && this.discoveryTarget() > 0; },
      icpCount: function () { return this.stats ? this.stats.icp.confirmed : 0; },
      icpTarget: function () { return this.stats && this.stats.icp.target ? this.stats.icp.target : this.discoveryTarget(); },
      icpPercent: function () { var t = this.icpTarget(); return t ? Math.min(100, Math.round(this.icpCount() / t * 100)) : 0; },
      needsVerification: function () { return this.stats ? this.stats.icp.needs_verification : 0; },
      qualifiedCount: function () { return this.stats ? this.stats.qualified.count : 0; },
      qualifiedTarget: function () { return this.stats ? this.stats.qualified.target : 0; },
      qualifiedPercent: function () { var t = this.qualifiedTarget(); return t ? Math.min(100, Math.round(this.qualifiedCount() / t * 100)) : 0; },
      deferredCount: function () { return this.run && this.run.counters ? (this.run.counters.deferred || 0) : 0; },
      incompleteProviders: function () {
        var p = (this.run && this.run.providers) || {};
        return Object.keys(p).filter(function (k) { return ["failed", "partial", "cancelled"].indexOf(p[k].status) >= 0; });
      },
      failedProviders: function () { return this.incompleteProviders(); },
      /* The notice for a run that just ended. Green only when every enabled source was searched completely. */
      outcome: function () {
        var r = this.run, c = r.counters || {}, p = r.providers || {}, bad = this.incompleteProviders();
        var saved = this.fmt(c.inserted) + " new and " + this.fmt(c.updated) + " updated companies were saved.";
        if (r.status === "failed") return { type: "error", title: "Search failed", message: (bad.length ? this.completeness().text.replace("Search incomplete: ", "") + " " : "") + saved };
        if (r.status === "interrupted") return { type: "error", title: "Search interrupted", message: "It stopped before all sources were searched. " + saved };
        if (r.status === "cancelled") return { type: "info", title: "Search cancelled", message: "Saved companies were kept." };
        if (bad.length || r.status === "completed_with_errors") {
          var names = bad.map(function (k) { return (p[k].label || k) + " " + p[k].status; }).join("; ") || "some sources did not finish";
          return { type: "warning", title: "Search incomplete", message: names + ". " + saved + " You can retry the incomplete sources." };
        }
        if (!r.sources_exhausted) return { type: "info", title: "Search finished, more to check", message: saved + (c.deferred ? " " + this.fmt(c.deferred) + " records are deferred." : " Some records or websites are still pending.") };
        return { type: "success", title: "Search complete", message: saved };
      },
      completeness: function () {
        var r = this.run; if (!r) return { ok: false, text: "" };
        var p = r.providers || {}, bad = [], off = [];
        Object.keys(p).forEach(function (k) {
          var st = p[k].status, l = p[k].label || k;
          if (st === "failed") bad.push(l + " failed");
          else if (st === "partial") bad.push(l + " partial");
          else if (st === "cancelled") bad.push(l + " cancelled");
          else if (st === "disabled") off.push(l);
        });
        if (r.status === "cancelled") return { ok: false, text: "Search cancelled before all sources were searched." };
        if (bad.length) return { ok: false, text: "Search incomplete: " + bad.join("; ") + "." };
        var tail = off.length ? " " + tr(off.length > 1 ? "{n} sources are not enabled (see Technical details)." : "{n} source is not enabled (see Technical details).", { n: off.length }) : "";
        if (r.sources_exhausted) return { ok: true, text: tr("All enabled sources completed.") + tail };
        return { ok: false, text: "Search incomplete: some records or websites are still pending." + tail };
      },
      providerRows: function () {
        var p = (this.run && this.run.providers) || {};
        return Object.keys(p).map(function (k) {
          var v = p[k], f = v.funnel || {};
          return { key: k, label: v.label || k, status: v.status || "pending", statusLabel: PROV_STATUS[v.status] || v.status,
            raw: f.raw != null ? f.raw : (v.raw != null ? v.raw : "–"), requests: v.requests != null ? v.requests : "–", cached: v.cache_hits != null ? v.cache_hits : "–",
            note: v.error || v.reason || (v.notes || []).join("; ") };
        });
      },
      elapsed: function () { return this.fmtDuration(this.run ? this.run.elapsed_seconds : 0); },
      fmtDuration: function (s) { s = Math.round(s || 0); var m = Math.floor(s / 60), r = s % 60; return m ? m + "m " + (r < 10 ? "0" : "") + r + "s" : r + "s"; },
      statusName: function (s) { return STATUS_NAMES[s] || s; },
      statusText: function () { return this.run ? STATUS_NAMES[this.run.status] || this.run.status : "—"; },
      runChip: function () { return this.run ? tr("Run #" + this.run.id) + " · " + tr(STATUS_NAMES[this.run.status] || this.run.status) : tr("No run yet"); },
      providerLabel: function () {
        if (!this.run) return "—";
        var key = this.run.current_provider, p = key && this.run.providers ? this.run.providers[key] : null;
        if (this.runActive && p) return p.label || key;
        return this.runActive ? "Preparing" : "—";
      },
      steps: function () {
        var r = this.run, c = (r && r.counters) || {}, cur = r ? (PHASE_ORDER[r.phase] != null ? PHASE_ORDER[r.phase] : 0) : -1;
        var finished = r && !this.runActive && r.status !== "queued";
        var f = this.fmt, providers = (r && r.providers) || {}, site = providers.website || {}, bad = this.incompleteProviders();
        var problem = { sources: bad.some(function (k) { return k !== "website"; }), sites: bad.indexOf("website") >= 0 };
        // A rerun may find every website already checked recently: that step is complete, not pending.
        var sitesCurrent = finished && !c.websites_checked && site.status === "succeeded";
        var defs = [
          { key: "sources", label: tr("Search public sources"), at: 0, count: c.raw ? tr(f(c.raw) + " records") : "", done: c.raw > 0 },
          { key: "locations", label: tr("Check location and relevance"), at: 1, count: c.raw ? tr(f((c.out_of_radius || 0)) + " outside · " + f((c.discarded || 0) + (c.excluded_records || 0)) + " irrelevant") : "", done: c.kept > 0 },
          { key: "dupes", label: tr("Merge duplicates"), at: 2, count: c.kept ? tr(f(c.duplicates || 0) + " merged") : "", done: c.groups > 0 },
          { key: "save", label: tr("Save companies"), at: 3, count: r ? tr(f(c.inserted || 0) + " new · " + f(c.updated || 0) + " updated") : "", done: (c.inserted || 0) + (c.updated || 0) > 0 },
          { key: "sites", label: tr("Verify official websites"), at: 4, count: c.websites_checked ? tr(f(c.websites_checked) + " checked") : (sitesCurrent ? tr("already up to date") : ""), done: c.websites_checked > 0 || sitesCurrent }
        ];
        return defs.map(function (d) {
          var state = "pending";
          if (r) {
            if (finished) state = problem[d.key] ? "problem" : d.done ? "done" : "pending";
            else if (cur === d.at) state = "active";
            else if (d.done) state = "done";
          }
          return { key: d.key, label: d.label, count: d.count, state: state };
        });
      },
      clock: function (iso) { if (!iso) return ""; var d = new Date(iso); return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }); },
      when: function (iso) { if (!iso) return "—"; return new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }); },

      // ------------------------------------------------------------ map
      buildMap: function () {
        var self = this, el = document.getElementById("d-map");
        if (!el || this.map) return;
        this.map = L.map(el, { zoomControl: false, attributionControl: true, minZoom: 5, maxZoom: 18, worldCopyJump: false })
          .setView(this.center || [49.4521, 11.0767], 10);
        var tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
          maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors'
        });
        tiles.on("tileload", function () { self.tileOk++; self.tilesFailed = false; });
        tiles.on("tileerror", function () { self.tileErr++; if (self.tileOk === 0 && self.tileErr >= 4) self.tilesFailed = true; });
        tiles.addTo(this.map);
        this.cluster = L.markerClusterGroup({
          showCoverageOnHover: false, maxClusterRadius: 48, spiderfyOnMaxZoom: true,
          iconCreateFunction: function (cl) {
            var n = cl.getChildCount(), s = n < 10 ? 38 : n < 50 ? 46 : 54;
            return L.divIcon({ html: "<span>" + n + "</span>", className: "d-cluster", iconSize: [s, s] });
          }
        });
        this.map.addLayer(this.cluster);
        this.map.attributionControl.setPrefix(false);
        setTimeout(function () { self.map.invalidateSize(); }, 200);
        window.addEventListener("resize", function () { if (self.map) self.map.invalidateSize(); });
      },
      setView: function (v) {
        this.view = v;
        var self = this;
        if (v === "map" && this.map) setTimeout(function () { self.map.invalidateSize(); self.drawRadius(); }, 60);
      },
      zoom: function (d) { if (this.map) this.map.setZoom(this.map.getZoom() + d); },
      drawRadius: function () {
        if (!this.map || !this.center) return;
        if (this.circle) this.map.removeLayer(this.circle);
        this.circle = L.circle(this.center, { radius: (this.run && this.run.criteria && this.run.criteria.radius_km ? this.run.criteria.radius_km : this.form.radius) * 1000,
          color: "#C2185B", weight: 3, opacity: .9, dashArray: "8 8", lineCap: "round", fill: true, fillColor: "#C2185B", fillOpacity: .03, interactive: false }).addTo(this.map);
        if (!this.markerCount) this.map.fitBounds(this.circle.getBounds(), { padding: [12, 12] });
      },
      fitResults: function () {
        if (!this.map) return;
        var self = this;
        setTimeout(function () {
          self.map.invalidateSize();
          if (self.markerCount > 0 && self.cluster.getBounds().isValid()) self.map.fitBounds(self.cluster.getBounds().pad(0.15), { maxZoom: 13 });
          else if (self.circle) self.map.fitBounds(self.circle.getBounds(), { padding: [12, 12] });
        }, 50);
      },
      loadMap: function () {
        var self = this;
        if (!this.campaignId) { this.mapItems = []; this.markerCount = 0; this.withoutCoords = 0; if (this.cluster) this.cluster.clearLayers(); return Promise.resolve(); }
        return api("/campaigns/" + this.campaignId + "/map?include_excluded=" + this.showExcluded).then(function (d) {
          self.mapItems = d.markers; self.markerCount = d.markers.length; self.withoutCoords = d.without_coordinates;
          if (!self.cluster) return;
          self.cluster.clearLayers(); self.markers = {};
          var layers = d.markers.map(function (m) {
            var mk = L.marker([m.lat, m.lon], { icon: pinIcon(m.status), title: m.name, riseOnHover: true, alt: m.name });
            mk.bindTooltip(m.name + (m.distance_km != null ? " · " + m.distance_km.toFixed(1) + " km" : ""), { direction: "top", offset: [0, -28] });
            mk.on("click", function () { self.openCompany(m.id); });
            self.markers[m.id] = mk;
            return mk;
          });
          self.cluster.addLayers(layers);
        });
      },
      emptyMapText: function () {
        if (!this.campaignId) return tr("No search has been run for this city yet.");
        return tr(this.withoutCoords > 0 ? "No companies with reliable coordinates yet." : "No companies saved yet.");
      },

      // ------------------------------------------------------------ company drawer
      openCompany: function (id) {
        this.activeId = id;
        var d = Alpine.store("drawer");
        d.show(document.activeElement);
        htmx.ajax("GET", "/discovery/companies/" + id + "/drawer", { target: "#drawer-body", swap: "innerHTML" });
        var title = document.getElementById("drawer-title"); if (title) title.textContent = "Company details";
        var mk = this.markers[id];
        if (mk && this.map && this.view === "map") { this.map.panTo(mk.getLatLng(), { animate: true }); }
      },

      // ------------------------------------------------------------ history
      openHistory: function () {
        var self = this;
        this.historyOpen = true; this.historyLoading = true;
        api("/runs?limit=100").then(function (d) { self.history = d.runs; }).catch(function (e) { self.formError = e.message; })
          .finally(function () { self.historyLoading = false; });
      },
      criteriaText: function (h) {
        var c = h.criteria || {}, g = (c.industries && c.industries.length ? c.industries.length : (this.defaultIndustries().length)) + " industries";
        return (c.radius_km || "?") + " km · " + (c.min_employees != null ? c.min_employees + "+ on-site" : "any size") + " · " + g + " · target " + (c.target || "?");
      },
      providerSummary: function (p) {
        if (p.status === "disabled") return " not enabled";
        if (p.status === "failed") return " failed";
        if (p.status === "skipped") return " skipped";
        var f = p.funnel || {}, parts = [];
        var raw = f.raw != null ? f.raw : p.raw;
        if (raw != null) parts.push(raw + (p.label && /website/i.test(p.label) ? " sites" : " records"));
        if (p.status === "partial") parts.push("partial");
        if (p.failed_requests) parts.push(p.failed_requests + " failed req.");
        return " " + (parts.join(" · ") || p.status);
      },
      toggleRunStats: function (h) {
        var self = this;
        if (h._stats) { h._stats = null; return; }
        api("/runs/" + h.id + "/stats").then(function (st) { h._stats = st; }).catch(function (e) { self.formError = e.message; });
      },
      reopenRun: function (h) {
        this.historyOpen = false;
        this.cityKey = h.city_key; this.lastCityKey = h.city_key;
        return this.loadCity(h.city_key, true, h);
      },
      rerun: function (h) {
        var self = this;
        this.historyOpen = false;
        api("/runs/" + h.id + "/rerun", { method: "POST" }).then(function (run) {
          self.cityKey = run.city_key; self.lastCityKey = run.city_key;
          return self.loadCity(run.city_key, true, run);
        }).catch(function (e) { Alpine.store("toast").push(e.message, "error"); });
      }
    }, window.discoverTable(api, API));
  };
})();
