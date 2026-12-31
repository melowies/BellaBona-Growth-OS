// Active nav state is rendered server-side; this keeps it correct after history navigation.
document.addEventListener("DOMContentLoaded", function () {
  var path = window.location.pathname;
  document.querySelectorAll(".sidebar .nav-item").forEach(function (link) {
    var href = link.getAttribute("href");
    var match = href === "/" ? path === "/" : path === href || path.indexOf(href + "/") === 0;
    link.classList.toggle("active", match);
    if (match) { link.setAttribute("aria-current", "page"); } else { link.removeAttribute("aria-current"); }
  });
});
