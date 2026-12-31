/* CRM forms: sends the entry and shows the page again as the server has it now. */
(function () {
  "use strict";

  function post(path, body) {
    return fetch("/api/v1/crm" + path, {
      method: "POST", headers: { "Accept": "application/json", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify(body)
    }).catch(function () { throw new Error("The application does not answer. Check that it is running."); }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Something in the form is not valid. Check dates and texts.");
        return data;
      });
    });
  }
  function showAgain(message) {
    var here = location.pathname + location.search;
    return htmx.ajax("GET", here, { target: "#page", select: "#page", swap: "outerHTML show:none" }).then(function () {
      Alpine.store("toast").push(message, "success");
      document.getElementById("page").focus({ preventScroll: true });
    });
  }

  document.addEventListener("alpine:init", function () {
    Alpine.data("crmForm", function (company) {
      return {
        status: "contacted", busy: false, error: "",
        save: function (form) {
          var self = this, body = {};
          new FormData(form).forEach(function (value, key) { if (String(value).trim()) body[key] = value; });
          body.is_simulated = body.kind !== "genuine"; delete body.kind;
          this.busy = true; this.error = "";
          post("/companies/" + company + "/status", body).then(function () {
            return showAgain("Saved. The next step is under open tasks.");
          }).catch(function (e) { self.error = e.message; }).finally(function () { self.busy = false; });
        },
      };
    });
    Alpine.data("crmTask", function (id) {
      return {
        busy: false,
        done: function () {
          var self = this;
          this.busy = true;
          post("/tasks/" + id, { done: true }).then(function () { return showAgain("Task done."); })
            .catch(function (e) { Alpine.store("toast").push(e.message, "error"); }).finally(function () { self.busy = false; });
        },
      };
    });
  });
})();
