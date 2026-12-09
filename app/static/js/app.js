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

  // ---- live updates ----
  // <main data-live="/api/changes"> marks a page that keeps itself current.
  // Every CHECK_MS it asks /api/changes for a fingerprint of the data; when
  // that moves, it fetches this same page again and swaps in the contents of
  // each [data-live-region]. Everything outside those regions (forms, open
  // panels, messages) is left alone. The new HTML is the server's own
  // autoescaped page, parsed with DOMParser (which runs no scripts).
  var main = document.querySelector("main[data-live]");
  if (!main || !window.fetch || !window.DOMParser) return;

  var CHECK_MS = 10000;
  var changesUrl = main.getAttribute("data-live");
  var status = document.querySelector(".live-status");
  var token = null, timer = null, busy = false, failed = false;

  function say(text, problem) {
    if (!status) return;
    status.hidden = false;
    status.textContent = text;
    status.classList.toggle("problem", !!problem);
  }
  function clock() {
    return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }
  function lost(why) {
    failed = true;
    say("Live updates paused: " + why + ". Retrying.", true);
  }
  function signedOut(r) {
    // Session ended: a full reload goes to the sign-in page.
    if (r.status === 401 || (r.redirected && /\/login/.test(r.url))) {
      window.location.reload();
      return true;
    }
    return false;
  }

  // Don't swap a region out from under someone using it.
  function busyRegion(region) {
    var a = document.activeElement;
    return a && a !== document.body && region.contains(a);
  }

  function refresh(newToken) {
    return fetch(window.location.href, { credentials: "same-origin", cache: "no-store",
                                         headers: { "X-PortPatrol-Live": "1" } })
      .then(function (r) {
        if (signedOut(r)) return;
        if (!r.ok) throw new Error(r.status === 503 ? "the database is unreachable" : "HTTP " + r.status);
        return r.text().then(function (html) {
          var doc = new DOMParser().parseFromString(html, "text/html");
          var deferred = false;
          document.querySelectorAll("[data-live-region]").forEach(function (region) {
            var name = region.getAttribute("data-live-region");
            var fresh = doc.querySelector('[data-live-region="' + name + '"]');
            if (!fresh) return;
            if (busyRegion(region)) { deferred = true; return; }
            region.replaceChildren.apply(region, Array.prototype.map.call(
              fresh.childNodes, function (n) { return document.importNode(n, true); }));
          });
          // A region in use is retried on the next check.
          if (!deferred) token = newToken;
          if (doc.title) document.title = doc.title;
          document.dispatchEvent(new CustomEvent("portpatrol:updated"));
          failed = false;
          say("Live, updated " + clock());
        });
      });
  }

  function check() {
    if (busy || document.hidden) return;
    busy = true;
    fetch(changesUrl, { credentials: "same-origin", cache: "no-store" })
      .then(function (r) {
        if (signedOut(r)) return;
        if (!r.ok) throw new Error(r.status === 503 ? "the database is unreachable" : "HTTP " + r.status);
        return r.json().then(function (data) {
          if (token === null) {             // first answer: the page is already current
            token = data.token;
            if (!failed) say("Live");
            return;
          }
          if (data.token !== token) return refresh(data.token);
          if (failed) { failed = false; say("Live, updated " + clock()); }
        });
      })
      .catch(function (err) {
        lost(err && err.message && !/fetch|network/i.test(err.message) ? err.message : "the server is not reachable");
      })
      .then(function () { busy = false; });
  }

  check();
  timer = setInterval(check, CHECK_MS);
  // A hidden tab stops checking; coming back checks at once.
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) check();
  });
})();
