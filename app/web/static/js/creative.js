/* Creative Studio: sends orders and decisions, then shows the page again as the server has it now. */
(function () {
  "use strict";

  function post(path, body) {
    return fetch("/api/v1/creative" + path, {
      method: "POST", headers: { "Accept": "application/json", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify(body)
    }).catch(function () { throw new Error(tr("The application does not answer. Check that it is running.")); }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : tr("Something in the form is not valid. Check the numbers."));
        return data;
      });
    });
  }
  function showAgain(message, values) {
    return htmx.ajax("GET", location.pathname + location.search, { target: "#page", select: "#page", swap: "outerHTML show:none" }).then(function () {
      Alpine.store("toast").push(tr(message, values), "success");
    });
  }

  document.addEventListener("alpine:init", function () {
    Alpine.data("creativeForm", function (path, language) {
      return {
        language: language, busy: false, error: "",
        init: function () {
          var self = this;
          this._follow = function (e) { self.language = e.detail; };
          window.addEventListener("content-language", this._follow);
        },
        destroy: function () { window.removeEventListener("content-language", this._follow); },
        send: function (form) {
          var self = this, body = {}, figures = path.slice(-8) === "/figures";
          Array.prototype.forEach.call(form.elements, function (el) {
            if (!el.name) return;
            body[el.name] = el.type === "checkbox" ? el.checked : el.type === "number" ? (el.value === "" && !el.required ? null : Number(el.value)) : el.value;
          });
          if (!figures) body.language = this.language;
          this.busy = true; this.error = "";
          post(path, body).then(function () { return showAgain(figures ? "Figures saved." : "Started. The creatives appear in the library one after the other."); })
            .catch(function (e) { self.error = e.message; }).finally(function () { self.busy = false; });
        },
      };
    });
    Alpine.data("creativeAction", function (path, body, message) {
      return {
        busy: false,
        run: function () {
          var self = this;
          this.busy = true;
          post(path, body).then(function (data) { return showAgain(message, data); })
            .catch(function (e) { Alpine.store("toast").push(e.message, "error"); }).finally(function () { self.busy = false; });
        },
      };
    });
  });
})();
