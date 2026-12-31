/* The results table of the Discover page: filters, sorting, paging, selection and the address bar.
   Mixed into discoverPage() in discover.js; density and visible columns come from dataTable() in ui.js. */
(function () {
  "use strict";

  var SORTS = ["distance", "name", "industry", "city", "employees", "completeness", "discovered"];
  var DESC_FIRST = ["employees", "completeness", "discovered"];
  var SIZES = [25, 50, 100];
  var FILTERS = ["q", "industry", "status", "verification", "completeness"];

  window.discoverTable = function (api, apiBase) {
    return {
      table: { q: "", industry: "", status: "", verification: "", completeness: "", sort: "distance", dir: "asc", page: 1, pageSize: SIZES[0],
        total: 0, allTotal: 0, pages: 1, items: [], industries: [], loading: false, error: "" },
      labels: {},
      _listCtx: 0,

      // ------------------------------------------------------------ address bar
      /* Unknown or malformed values fall back to the default, as on the Companies page. */
      readUrl: function () {
        var p = new URLSearchParams(window.location.search), t = this.table, labels = this.labels;
        var get = function (k) { return p.get(k) || ""; };
        t.q = get("q").trim().slice(0, 200);
        t.industry = /^[a-z0-9_]{1,60}$/.test(get("industry")) ? get("industry") : "";
        ["status", "verification", "completeness"].forEach(function (k) { t[k] = Object.keys(labels[k] || {}).indexOf(get(k)) >= 0 ? get(k) : ""; });
        t.sort = SORTS.indexOf(get("sort")) >= 0 ? get("sort") : "distance";
        t.dir = get("dir") === "desc" ? "desc" : "asc";
        t.pageSize = SIZES.indexOf(+get("size")) >= 0 ? +get("size") : SIZES[0];
        t.page = /^[1-9]\d{0,5}$/.test(get("page")) ? +get("page") : 1;
        this.showExcluded = get("excluded") === "true";
      },
      writeUrl: function () {
        var t = this.table, url = new URL(window.location.href);
        var state = { city: this.cityKey, q: t.q.trim(), industry: t.industry, status: t.status, verification: t.verification, completeness: t.completeness,
          excluded: this.showExcluded ? "true" : "", sort: t.sort === "distance" ? "" : t.sort, dir: t.dir === "asc" ? "" : t.dir,
          size: t.pageSize === SIZES[0] ? "" : t.pageSize, page: t.page === 1 ? "" : t.page };
        Object.keys(state).forEach(function (k) { if (state[k]) url.searchParams.set(k, state[k]); else url.searchParams.delete(k); });
        if (url.href !== window.location.href) history.replaceState(history.state, "", url);
      },

      // ------------------------------------------------------------ loading
      /* What decides the rows. The table and the CSV export both use it, so they cannot differ. */
      tableParams: function () {
        var t = this.table;
        return new URLSearchParams({ q: t.q.trim(), industry: t.industry, status: t.status, verification: t.verification, completeness: t.completeness,
          sort: t.sort, direction: t.dir, include_excluded: this.showExcluded || t.status === "excluded" });
      },
      /* Only the newest request may write: a slow reply for an earlier filter or city is dropped. */
      loadCompanies: function () {
        var self = this, t = this.table, ctx = ++this._listCtx;
        this.writeUrl();
        if (!this.campaignId) { t.items = []; t.total = t.allTotal = 0; t.pages = t.page = 1; t.loading = false; t.error = ""; this.writeUrl(); return Promise.resolve(); }
        var p = this.tableParams();
        p.set("page", t.page); p.set("page_size", t.pageSize);
        return api("/campaigns/" + this.campaignId + "/companies?" + p.toString()).then(function (d) {
          if (ctx !== self._listCtx) return;
          t.items = d.items; t.total = d.total; t.allTotal = d.all_total; t.pages = d.pages; t.page = d.page; t.industries = d.industries || [];
          t.error = ""; self.writeUrl();
        }).catch(function (e) { if (ctx === self._listCtx) t.error = e.message || "Request failed"; })
          .finally(function () { if (ctx === self._listCtx) t.loading = false; });
      },
      /* A change made by the user: the old rows stay, dimmed, until the new ones arrive. */
      changeTable: function (page) { this.table.page = page || 1; this.table.loading = true; return this.loadCompanies(); },
      /* Selected rows may no longer match, and the export must contain what the button says. */
      filterTable: function () { this.selected = new Set(); return this.changeTable(); },
      setExcluded: function (on) { this.showExcluded = on; this.loadMap(); return this.filterTable(); },

      // ------------------------------------------------------------ filters
      industryName: function (key) {
        if (key === "unknown") return tr("Industry not known");
        var hit = this.table.industries.filter(function (i) { return i[0] === key; })[0];
        return hit ? hit[1] : key.replace(/_/g, " ").replace(/^./, function (c) { return c.toUpperCase(); });
      },
      /* The chosen industry stays an option even when this city has no company in it. */
      industryOptions: function () {
        var self = this, keys = this.table.industries.map(function (i) { return i[0]; });
        if (this.table.industry && keys.indexOf(this.table.industry) < 0) keys.push(this.table.industry);
        return keys.map(function (k) { return [k, self.industryName(k)]; })
          .sort(function (a, b) { return (a[0] === "unknown") - (b[0] === "unknown") || a[1].localeCompare(b[1]); });
      },
      chips: function () {
        var self = this, t = this.table;
        var out = FILTERS.filter(function (k) { return t[k].trim(); }).map(function (k) {
          return { key: k, label: k === "q" ? "\u201c" + t.q.trim() + "\u201d" : k === "industry" ? self.industryName(t.industry)
            : (k === "status" ? "Status: " : "") + self.labels[k][t[k]] };
        });
        if (this.showExcluded) out.push({ key: "excluded", label: tr("Including excluded") });
        return out;
      },
      removeFilter: function (key) {
        if (key === "excluded") return this.setExcluded(false);
        this.table[key] = "";
        return this.filterTable();
      },
      clearFilters: function () {
        var t = this.table;
        FILTERS.forEach(function (k) { t[k] = ""; });
        return this.showExcluded ? this.setExcluded(false) : this.filterTable();
      },
      countText: function () {
        var t = this.table, filtered = this.chips().length > 0;
        return (filtered ? this.fmt(t.total) + tr(" of ") : "") + tr(this.fmt(t.allTotal) + (t.allTotal === 1 ? " company" : " companies"));
      },

      // ------------------------------------------------------------ sorting and paging
      setTableSort: function (key, dir) { this.table.sort = key; this.table.dir = dir; return this.changeTable(); },
      sortBy: function (key) {
        var t = this.table;
        return this.setTableSort(key, t.sort === key ? (t.dir === "asc" ? "desc" : "asc") : (DESC_FIRST.indexOf(key) >= 0 ? "desc" : "asc"));
      },
      ariaSort: function (key) { return this.table.sort === key ? (this.table.dir === "asc" ? "ascending" : "descending") : null; },
      goPage: function (p) {
        this.changeTable(Math.max(1, Math.min(this.table.pages, p))).then(function () {
          var frame = document.getElementById("d-frame");
          if (frame) frame.scrollTop = 0;
          document.getElementById("d-filters").scrollIntoView({ block: "start" });
        });
      },
      rangeText: function () {
        var t = this.table;
        return tr("Showing {from} to {to} of {all}", { from: this.fmt((t.page - 1) * t.pageSize + 1), to: this.fmt(Math.min(t.total, t.page * t.pageSize)), all: this.fmt(t.total) });
      },

      // ------------------------------------------------------------ rows
      siteCountLabel: function (quality) { return tr({ verified: "On site, verified", estimated: "On site, estimated" }[quality] || "On site, unsupported estimate"); },
      noAddress: function (r) {
        if (r.company_address) return "The address of this site is not known. Company address: " + r.company_address;
        return tr(r.latitude != null ? "Only a map position is known, not an address." : "No address or map position is recorded.");
      },
      day: function (iso) { return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }); },
      /* A click on the row opens the company, except on a control or while text is being selected. */
      rowClick: function (ev, id) {
        if (ev.target.closest("a, button, input, label, [data-col='select']") || String(window.getSelection())) return;
        this.openCompany(id);
      },
      allSelected: function () { var it = this.table.items; return it.length > 0 && it.every(function (r) { return this.selected.has(r.id); }, this); },
      toggleAll: function (on) { var s = new Set(this.selected); this.table.items.forEach(function (r) { on ? s.add(r.id) : s.delete(r.id); }); this.selected = s; },
      toggleRow: function (id, on) { var s = new Set(this.selected); on ? s.add(id) : s.delete(id); this.selected = s; },
      exportCsv: function () {
        if (!this.campaignId) return;
        var p = this.tableParams();
        if (this.selected.size) p.set("ids", Array.from(this.selected).join(","));
        window.location.href = apiBase + "/campaigns/" + this.campaignId + "/export.csv?" + p.toString();
      }
    };
  };
})();
