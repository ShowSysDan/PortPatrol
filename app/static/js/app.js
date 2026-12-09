/* PortPatrol: small page behaviours shared by every page. */
(function () {
  "use strict";
  // <form data-confirm="..."> asks before submitting. The text is read from
  // an (HTML-escaped) attribute, never built into inline JavaScript, so a
  // switch name reported over SNMP can't inject script.
  document.addEventListener("submit", function (e) {
    var msg = e.target.getAttribute && e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) e.preventDefault();
  });
})();
