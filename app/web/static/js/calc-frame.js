/* The calculator preview is as high as the page inside it. Both come from this application. */
"use strict";
(function () {
  var frame = document.querySelector("iframe.calc-frame");
  if (!frame) return;
  function watch() {
    var body = frame.contentDocument && frame.contentDocument.body;
    if (!body || !body.childElementCount) return;
    new ResizeObserver(function () { frame.style.height = Math.ceil(body.getBoundingClientRect().height) + 2 + "px"; }).observe(body);
  }
  frame.addEventListener("load", watch);
  if (frame.contentDocument && frame.contentDocument.readyState === "complete") watch();
})();
