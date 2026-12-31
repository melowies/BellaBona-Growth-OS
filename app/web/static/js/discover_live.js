/* Public demo: one small search of the public map, on request. */
(function () {
  "use strict";
  document.addEventListener("alpine:init", function () {
    Alpine.data("liveSearch", function () {
      return {
        city: "nuremberg", busy: false, error: "", summary: "", companies: [],
        search: function () {
          var self = this;
          this.busy = true; this.error = this.summary = ""; this.companies = [];
          fetch("/discovery-live", { method: "POST", credentials: "same-origin", headers: { "Accept": "application/json", "Content-Type": "application/json" }, body: JSON.stringify({ city: this.city }) })
            .catch(function () { throw new Error(tr("The application does not answer. Check that it is running.")); })
            .then(function (r) {
              return r.json().catch(function () { return {}; }).then(function (data) {
                if (!r.ok) throw new Error(tr(typeof data.detail === "string" ? data.detail : "Something in the form is not valid. Check the numbers."));
                self.companies = data.companies;
                var values = { n: data.companies.length, city: data.city, time: new Date(data.fetched_at).toLocaleTimeString(document.documentElement.lang) };
                self.summary = data.cached ? tr("{n} places in {city}. Saved answer from {time}, not asked again.", values) : tr("{n} places in {city}, asked just now at {time}.", values);
              });
            }).catch(function (e) { self.error = e.message; }).finally(function () { self.busy = false; });
        }
      };
    });
  });
})();
