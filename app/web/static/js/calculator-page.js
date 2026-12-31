/* Connects the form with the calculation and sends the enquiry. */
"use strict";
(() => {
  const v = JSON.parse(document.getElementById("values").textContent);
  const $ = (id) => document.getElementById(id);
  let lang = "de";
  const locale = () => (lang === "en" ? "en-GB" : "de-DE");
  const L = (de, en) => (lang === "en" ? en : de);
  const euro = (c) => (c / 100).toLocaleString(locale(), { style: "currency", currency: "EUR" });
  const num = (n) => n.toLocaleString(locale());
  const money = (c) => (c / 100).toFixed(2).replace(".", L(",", "."));
  const FIELDS = ["people", "days", "participation", "price", "subsidy"];
  let result = null;

  // The public demo takes reserved domains only, which can never receive mail. The same rule as in cloudflare/lib/intake.js.
  const testAddress = (email) => {
    const domain = email.slice(email.lastIndexOf("@") + 1).toLowerCase();
    return ["example.com", "example.org", "example.net"].includes(domain) || [".test", ".example", ".invalid"].some((end) => domain.endsWith(end));
  };

  function message(id, text) {
    $(id + "-error").textContent = text || "";
    $(id).setAttribute("aria-invalid", text ? "true" : "false");
  }

  function update() {
    const year = $("year").value;
    const { input, errors } = Calculator.read(Object.fromEntries(FIELDS.map((f) => [f, $(f).value])), v, lang);
    FIELDS.forEach((f) => message(f, errors[f]));
    const ok = !Object.keys(errors).length;
    $("result").hidden = !ok;
    $("no-result").hidden = ok;
    for (const block of document.querySelectorAll("[data-year]")) block.hidden = block.dataset.year !== year;
    if (!ok) { result = null; return; }
    const r = Calculator.calculate(input, v, year);
    result = { input, r, year };
    const put = (id, text) => { $(id).textContent = text; };
    put("total-label", r.overLimit ? L("Zuschüsse pro Monat, ohne Steuer", "Subsidies per month, without tax") : L("Kosten für das Unternehmen pro Monat", "Cost to the company per month"));
    put("total", euro(r.overLimit ? r.subsidies : r.total));
    put("own", euro(r.own));
    put("per-eater", r.overLimit ? L("offen", "open") : euro(r.perEater));
    put("tax", r.overLimit ? L("offen", "open") : euro(r.flat + r.soli));
    const state = r.overLimit ? "over" : r.benefit ? "taxed" : "free";
    $("verdict").dataset.state = state;
    put("verdict-title", {
      free: L("Keine Lohnsteuer auf das Essen", "No wage tax on the meal"),
      taxed: L("Ein Teil des Essens ist steuerpflichtig", "Part of the meal is taxable"),
      over: L("Zuschuss über der Grenze", "Subsidy above the limit"),
    }[state]);
    put("verdict-text", {
      free: L(`Die Mitarbeitenden zahlen selbst ${euro(r.own)}. Das ist mindestens der Sachbezugswert von ${euro(r.meal)}, also bleibt kein geldwerter Vorteil.`,
        `Employees pay ${euro(r.own)} themselves. That is at least the official meal value of ${euro(r.meal)}, so no taxable benefit remains.`),
      taxed: L(`Die Mitarbeitenden zahlen selbst ${euro(r.own)}, der Sachbezugswert ist ${euro(r.meal)}. Die Differenz von ${euro(r.benefit)} pro Essen versteuert das Unternehmen pauschal.`,
        `Employees pay ${euro(r.own)} themselves and the official meal value is ${euro(r.meal)}. The company pays flat-rate tax on the difference of ${euro(r.benefit)} per meal.`),
      over: L(`Der einfache Ansatz mit dem Sachbezugswert gilt nur bis zu einem Zuschuss von ${euro(r.limit)} pro Essen. Darüber muss die Steuer einzeln geklärt werden. Deshalb zeigen wir hier keine.`,
        `The simple approach with the official meal value applies only up to a subsidy of ${euro(r.limit)} per meal. Above that the tax has to be clarified case by case, so none is shown.`),
    }[state]);
    $("best").hidden = state === "free" && input.subsidy === r.bestSubsidy;
    $("best").textContent = `${L("Höchster Zuschuss ohne Steuer", "Highest subsidy without tax")}: ${euro(r.bestSubsidy)}. ${L("Übernehmen", "Apply")}`;
    const count = (n, one, many) => `${num(n)} ${n === 1 ? one : many}`;
    const percent = (n) => String(n).replace(".", L(",", "."));
    const rows = [
      [L("Teilnehmende", "Participants"), `${num(input.people)} × ${input.participation} %`, count(r.eaters, L("Person", "person"), L("Personen", "people"))],
      [L("Essen pro Monat", "Meals per month"), `${num(r.eaters)} × ${count(input.days, L("Tag", "day"), L("Tage", "days"))}`, num(r.meals)],
      [L("Zuschüsse", "Subsidies"), `${num(r.meals)} × ${euro(input.subsidy)}`, euro(r.subsidies)],
      [L("Eigenanteil pro Essen", "Own share per meal"), `${euro(input.price)} − ${euro(input.subsidy)}`, euro(r.own)],
    ];
    if (r.overLimit) rows.push([L("Grenze für den Zuschuss", "Subsidy limit"), `${euro(r.meal)} + ${euro(v.margin)}`, euro(r.limit)]);
    else rows.push(
      [L("Geldwerter Vorteil pro Essen", "Taxable benefit per meal"), r.benefit ? `${euro(r.meal)} − ${euro(r.own)}` : L("Eigenanteil deckt den Sachbezugswert", "Own share covers the official value"), euro(r.benefit)],
      [L("Pauschale Lohnsteuer", "Flat-rate wage tax"), `${num(r.meals)} × ${euro(r.benefit)} × ${percent(v.flat_percent)} %`, euro(r.flat)],
      [L("Solidaritätszuschlag", "Solidarity surcharge"), `${euro(r.flat)} × ${percent(v.soli_percent)} %`, euro(r.soli)],
      [L("Kosten für das Unternehmen", "Cost to the company"), L("Zuschüsse + Steuer", "Subsidies + tax"), euro(r.total)],
    );
    $("steps").replaceChildren(...rows.map(([name, how, value]) => {
      const tr = document.createElement("tr");
      const th = document.createElement("th"); th.scope = "row"; th.textContent = name;
      const small = document.createElement("span"); small.textContent = how; th.append(small);
      const td = document.createElement("td"); td.textContent = value;
      tr.append(th, td);
      return tr;
    }));
  }

  /* One line for sales, in the language of the CRM. */
  function calculation() {
    if (!result) return "";
    const { input: i, r, year } = result;
    const eur = (c) => (c / 100).toFixed(2) + " EUR";
    return `${i.people} people, ${i.participation}% take part, ${i.days} days per month, meal ${eur(i.price)}, subsidy ${eur(i.subsidy)}, `
      + (r.overLimit ? `above the subsidy limit of ${year}, tax open` : `cost ${eur(r.total)} per month incl. ${eur(r.flat + r.soli)} tax (values of ${year})`);
  }

  // Made once per visit. Sending again after an error therefore cannot create a second enquiry.
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");

  async function send(event) {
    event.preventDefault();
    if ($("send").disabled) return;
    const value = (f) => $(f).value.trim();
    const employees = Calculator.parseCount(value("employees"));
    const errors = {
      name: value("name").length < 2 && L("Bitte Ihren Namen eingeben.", "Please enter your name."),
      company: value("company").length < 2 && L("Bitte den Namen des Unternehmens eingeben.", "Please enter the company name."),
      email: !/^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>.]{2,}$/.test(value("email")) && L("Bitte eine gültige E-Mail-Adresse eingeben.", "Please enter a valid email address.")
        || v.demo && !testAddress(value("email")) && L("Demo: nur Test-Adressen, zum Beispiel erika@example.com oder eine Endung .test, .example, .invalid.", "Demo: test addresses only, for example erika@example.com or an ending .test, .example, .invalid."),
      employees: (!employees || employees > 1000000) && L("Bitte die Zahl der Mitarbeitenden eingeben.", "Please enter the number of employees."),
      consent: !$("consent").checked && L("Ohne Ihre Einwilligung können wir die Anfrage nicht annehmen.", "We cannot accept the enquiry without your consent."),
    };
    Object.entries(errors).forEach(([f, text]) => message(f, text));
    const first = Object.keys(errors).find((f) => errors[f]);
    if (first) { $(first).focus(); return; }
    const button = $("send");
    button.disabled = true;
    $("send-error").textContent = "";
    try {
      const response = await fetch(v.submit_url, {
        method: "POST", headers: { "Content-Type": "application/json" }, signal: AbortSignal.timeout(20000),
        body: JSON.stringify({ id, name: value("name"), company: value("company"), email: value("email"), employees, consent: true, calculation: calculation(), website: $("website").value }),
      });
      if (!response.ok) throw new Error(String(response.status));
      $("lead-form").hidden = true;
      $("thanks").hidden = false;
      $("thanks").focus();
    } catch {
      $("send-error").textContent = L("Die Anfrage konnte nicht gesendet werden. Ihre Angaben sind noch da. Bitte versuchen Sie es noch einmal.", "The enquiry could not be sent. Your entries are still here. Please try again.");
      button.disabled = false;
    }
  }

  /* Both languages are in the page. Switching keeps every entry and stores nothing on the visitor's device. */
  function setLanguage(next) {
    lang = next === "en" ? "en" : "de";
    document.documentElement.lang = lang;
    document.title = L("Was kostet ein Essenszuschuss? Rechner für Unternehmen", "What does a meal subsidy cost? Calculator for companies");
    for (const button of document.querySelectorAll("[data-set-lang]")) button.setAttribute("aria-pressed", String(button.dataset.setLang === lang));
    for (const field of document.querySelectorAll("[data-ph-de]")) field.placeholder = lang === "en" ? field.dataset.phEn : field.dataset.phDe;
    for (const id of ["price", "subsidy"]) {
      const cents = Calculator.parseMoney($(id).value);
      if (cents !== null) $(id).value = money(cents);
    }
    for (const id of ["name", "company", "email", "employees", "consent"]) message(id, "");
    $("send-error").textContent = "";
    update();
  }

  $("year").value = String(Calculator.yearFor(new Date(), v.years));
  for (const button of document.querySelectorAll("[data-set-lang]")) button.addEventListener("click", () => setLanguage(button.dataset.setLang));
  [...FIELDS, "year"].forEach((f) => $(f).addEventListener("input", update));
  let typed = false;
  $("employees").addEventListener("input", () => { typed = true; });
  $("people").addEventListener("input", () => { if (!typed) $("employees").value = $("people").value; });
  $("best").addEventListener("click", () => {
    $("subsidy").value = money(result.r.bestSubsidy);
    update();
    $("subsidy").focus();
  });
  $("calc-form").addEventListener("submit", (e) => e.preventDefault());
  $("lead-form").addEventListener("submit", send);
  // A message disappears as soon as its field is being corrected.
  for (const id of ["name", "company", "email", "employees", "consent"]) $(id).addEventListener("input", () => message(id, ""));
  $("app").hidden = false;
  setLanguage(new URLSearchParams(location.search).get("lang") || v.lang);
})();
