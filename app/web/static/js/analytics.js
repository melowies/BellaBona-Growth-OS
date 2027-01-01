/* The sliders write into the assumption fields; the page then recalculates as if the number was typed. */
"use strict";
document.addEventListener("input", function (event) {
  var slider = event.target.closest("input[type=range][data-input]");
  if (slider) {
    var field = document.getElementById(slider.dataset.input);
    slider.parentElement.querySelector("output").textContent = slider.value + " " + slider.dataset.unit;
    field.value = slider.value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    return;
  }
  var changed = event.target.id && document.querySelector('input[type=range][data-input="' + event.target.id + '"]');
  if (changed && event.isTrusted) {
    changed.value = event.target.value;
    changed.parentElement.querySelector("output").textContent = event.target.value + " " + changed.dataset.unit;
  }
});
