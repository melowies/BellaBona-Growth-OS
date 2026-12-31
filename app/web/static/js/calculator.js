/* The calculation, without any access to the page. Money is in cents. tests/test_lead_magnet.py runs this very file. */
"use strict";
const Calculator = {
  parseMoney(text) {
    const m = /^(\d{1,3})(?:[.,](\d{1,2}))?$/.exec(String(text).replace(/€/g, "").trim());
    return m ? Number(m[1]) * 100 + Number((m[2] || "0").padEnd(2, "0")) : null;
  },

  parseCount(text) {
    const t = String(text).replace(/%/g, "").trim();
    return /^(\d{1,7}|\d{1,3}([.,]\d{3})+)$/.test(t) ? Number(t.replace(/[.,]/g, "")) : null;
  },

  /* The year in Germany, whatever clock the visitor has. A year without confirmed values falls back to the last one that has them. */
  yearFor(now, years) {
    const year = Number(new Intl.DateTimeFormat("en", { timeZone: "Europe/Berlin", year: "numeric" }).format(now));
    const known = Object.keys(years).map(Number).sort((a, b) => a - b);
    return known.filter((y) => y <= year).pop() || known[0];
  },

  /* Text of the form in, numbers or messages out. */
  read(form, v, lang = "de") {
    const en = lang === "en";
    const euro = (c) => (c / 100).toFixed(2).replace(".", en ? "." : ",") + " €";
    const out = {
      people: this.parseCount(form.people), days: this.parseCount(form.days), participation: this.parseCount(form.participation),
      price: this.parseMoney(form.price), subsidy: this.parseMoney(form.subsidy),
    };
    const errors = {};
    const whole = (key, low, high, unit) => {
      if (out[key] === null || out[key] < low || out[key] > high) errors[key] = en
        ? `Please enter a whole number from ${low} to ${high.toLocaleString("en-GB")}${unit}.`
        : `Bitte eine ganze Zahl von ${low} bis ${high.toLocaleString("de-DE")}${unit} eingeben.`;
    };
    whole("people", 1, 100000, "");
    whole("days", 1, 23, "");
    whole("participation", 1, 100, en ? " percent" : " Prozent");
    if (out.price === null || out.price < v.price_min || out.price > v.price_max) errors.price = en ? `Please enter a price from ${euro(v.price_min)} to ${euro(v.price_max)}.` : `Bitte einen Preis von ${euro(v.price_min)} bis ${euro(v.price_max)} eingeben.`;
    if (out.subsidy === null) errors.subsidy = en ? "Please enter an amount, for example 4.00." : "Bitte einen Betrag eingeben, zum Beispiel 4,00.";
    else if (!errors.price && out.subsidy > out.price) errors.subsidy = en ? "The subsidy cannot be higher than the price of the meal." : "Der Zuschuss kann nicht höher sein als der Preis des Essens.";
    return { input: out, errors };
  },

  calculate({ people, days, participation, price, subsidy }, v, year) {
    const meal = v.years[year].meal;
    const eaters = Math.max(1, Math.round((people * participation) / 100));
    const meals = eaters * days;
    const own = price - subsidy;
    const benefit = Math.max(0, meal - own);
    const limit = meal + v.margin;
    const overLimit = subsidy > limit;
    const subsidies = meals * subsidy;
    // No tax is shown above the limit: the simple rule for meals no longer applies there.
    const flat = overLimit ? null : Math.round((meals * benefit * v.flat_percent) / 100);
    const soli = overLimit ? null : Math.floor((flat * Math.round(v.soli_percent * 10)) / 1000);
    const total = overLimit ? null : subsidies + flat + soli;
    return {
      meal, eaters, meals, own, benefit, limit, overLimit, subsidies, flat, soli, total,
      perEater: overLimit ? null : Math.round(total / eaters),
      bestSubsidy: Math.max(0, Math.min(price - meal, limit)),  // the highest subsidy that causes no tax
    };
  },
};
if (typeof module !== "undefined") module.exports = Calculator;
