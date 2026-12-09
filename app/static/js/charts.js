/* PortPatrol charts: small hand-drawn SVG charts with no outside libraries,
   so the pages work on a network with no internet access. */
window.PortPatrol = (function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";

  function svgEl(tag, attrs, parent) {
    var node = document.createElementNS(NS, tag);
    for (var k in attrs) node.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(node);
    return node;
  }
  function htmlEl(tag, cls, text, parent) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    if (parent) parent.appendChild(node);
    return node;
  }
  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  // ---- scales and formats ----
  function niceTicks(min, max, target) {
    var span = max - min || 1;
    var rough = span / target;
    var pow = Math.pow(10, Math.floor(Math.log10(rough)));
    var step = [1, 2, 5, 10].map(function (m) { return m * pow; })
      .filter(function (s) { return s >= rough; })[0];
    var ticks = [];
    for (var v = Math.ceil(min / step) * step; v <= max + step * 1e-9; v += step) {
      ticks.push(Math.round(v / step) * step);
    }
    return ticks;
  }
  function compact(n) {
    if (n >= 1e6) return (n / 1e6).toFixed(n >= 1e7 ? 0 : 1).replace(/\.0$/, "") + "M";
    if (n >= 1e4) return Math.round(n / 1e3) + "K";
    return n.toLocaleString();
  }
  function clock(ms) {
    return new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }
  function dayLabel(ms) {
    return new Date(ms).toLocaleDateString([], { month: "short", day: "numeric" });
  }
  function stamp(ms, longRange) {
    return longRange ? dayLabel(ms) + " " + clock(ms) : clock(ms);
  }

  // ---- one shared tooltip ----
  var tip;
  function showTip(build, x, y) {
    if (!tip) tip = htmlEl("div", "chart-tip", null, document.body);
    tip.textContent = "";
    build(tip);
    tip.style.display = "block";
    var box = tip.getBoundingClientRect();
    var left = x + 14;
    if (left + box.width > window.innerWidth - 8) left = x - box.width - 14;
    tip.style.left = Math.max(8, left) + "px";
    tip.style.top = Math.max(8, y - box.height - 10) + "px";
  }
  function hideTip() { if (tip) tip.style.display = "none"; }

  // ---- shared frame: axes, gridlines, time ticks ----
  function frame(fig, cfg, yMin, yMax, yFormat) {
    var W = Math.max(280, fig.clientWidth), H = 190;
    var m = { l: 46, r: 14, t: 12, b: 24 };
    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, height: H, tabindex: 0, role: "img",
                             "aria-label": cfg.label }, fig);
    var x = function (t) { return m.l + (t - cfg.from) / (cfg.to - cfg.from) * (W - m.l - m.r); };
    var y = function (v) { return H - m.b - (v - yMin) / (yMax - yMin) * (H - m.t - m.b); };
    niceTicks(yMin, yMax, 4).forEach(function (v) {
      svgEl("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), stroke: cssVar("--line"), "stroke-width": 1 }, svg);
      svgEl("text", { x: m.l - 8, y: y(v) + 4, "text-anchor": "end" }, svg).textContent = yFormat(v);
    });
    svgEl("line", { x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b, stroke: cssVar("--axis"), "stroke-width": 1 }, svg);
    var longRange = cfg.to - cfg.from > 26 * 3600 * 1000;
    var n = W < 420 ? 3 : 5;
    for (var i = 0; i < n; i++) {
      var t = cfg.from + (cfg.to - cfg.from) * i / (n - 1);
      var anchor = i === 0 ? "start" : i === n - 1 ? "end" : "middle";
      svgEl("text", { x: x(t), y: H - 6, "text-anchor": anchor }, svg).textContent =
        longRange ? dayLabel(t) : clock(t);
    }
    return { svg: svg, x: x, y: y, W: W, H: H, m: m, longRange: longRange };
  }

  function tableView(fig, headers, rows) {
    var details = htmlEl("details", null, null, fig);
    htmlEl("summary", null, "Show as table", details);
    var scroll = htmlEl("div", "scroll", null, details);
    var table = htmlEl("table", "data", null, scroll);
    var head = htmlEl("tr", null, null, htmlEl("thead", null, null, table));
    headers.forEach(function (h, i) { htmlEl("th", i ? "n" : null, h, head).scope = "col"; });
    var body = htmlEl("tbody", null, null, table);
    rows.forEach(function (r) {
      var tr = htmlEl("tr", null, null, body);
      r.forEach(function (cell, i) { htmlEl("td", i ? "n" : null, cell, tr); });
    });
  }

  function caption(fig, item) {
    var cap = htmlEl("figcaption", null, item.port, fig);
    if (item.alias) htmlEl("span", "alias", item.alias, cap);
    return htmlEl("p", "sub", null, fig);
  }

  // ---- line chart: receive and transmit level for one optic ----
  function opticChart(fig, item, data) {
    var series = [
      { name: "Receive", color: cssVar("--rx"), at: 1 },
      { name: "Transmit", color: cssVar("--tx"), at: 2 }
    ];
    var sub = caption(fig, item);
    series.forEach(function (s) {
      var key = htmlEl("span", "key", null, sub);
      htmlEl("i", null, null, key).style.borderColor = s.color;
      key.appendChild(document.createTextNode(s.name));
    });
    htmlEl("span", null, "dBm" + (item.part ? ", " + item.part : ""), sub);

    var floor = item.floor != null ? item.floor : data.rx_min;   // the module model's own, else global
    var pts = item.points, values = [floor];
    pts.forEach(function (p) { if (p[1] != null) values.push(p[1]); if (p[2] != null) values.push(p[2]); });
    var lo = Math.floor(Math.min.apply(null, values) - 0.5), hi = Math.ceil(Math.max.apply(null, values) + 0.5);
    var f = frame(fig, { from: data.from, to: data.to, label: item.port + " optical level over time" },
                  lo, hi, function (v) { return v.toFixed(0); });

    // the alert floor
    svgEl("line", { x1: f.m.l, x2: f.W - f.m.r, y1: f.y(floor), y2: f.y(floor),
                    stroke: cssVar("--ink-2"), "stroke-width": 1 }, f.svg);
    svgEl("text", { x: f.m.l + 4, y: f.y(floor) - 5, "class": "halo" }, f.svg)
      .textContent = "receive floor " + floor + " dBm";

    series.forEach(function (s) {
      var d = "", prev = null, last = null;
      pts.forEach(function (p) {
        if (p[s.at] == null) return;
        var gap = prev === null || p[0] - prev > data.bucket_ms * 3;   // break the line across missing data
        d += (gap ? "M" : "L") + f.x(p[0]).toFixed(1) + " " + f.y(p[s.at]).toFixed(1);
        prev = p[0]; last = p;
      });
      svgEl("path", { d: d, fill: "none", stroke: s.color, "stroke-width": 2,
                      "stroke-linejoin": "round", "stroke-linecap": "round" }, f.svg);
      if (last) svgEl("circle", { cx: f.x(last[0]), cy: f.y(last[s.at]), r: 4, fill: s.color,
                                  stroke: cssVar("--surface"), "stroke-width": 2 }, f.svg);
    });

    // crosshair + tooltip, by pointer or arrow keys
    var hair = svgEl("line", { y1: f.m.t, y2: f.H - f.m.b, stroke: cssVar("--ink-2"), "stroke-width": 1,
                               visibility: "hidden" }, f.svg);
    var current = -1;
    function show(i) {
      if (!pts.length) return;
      current = Math.max(0, Math.min(pts.length - 1, i));
      var p = pts[current], px = f.x(p[0]);
      hair.setAttribute("x1", px); hair.setAttribute("x2", px); hair.setAttribute("visibility", "visible");
      var box = f.svg.getBoundingClientRect();
      showTip(function (t) {
        htmlEl("div", "t", stamp(p[0], f.longRange), t);
        series.forEach(function (s) {
          var row = htmlEl("div", null, null, t);
          htmlEl("b", null, p[s.at] == null ? "n/a" : p[s.at].toFixed(2) + " dBm", row);
          var key = htmlEl("span", "key", null, row);
          htmlEl("i", null, null, key).style.borderColor = s.color;
          key.appendChild(document.createTextNode(s.name));
        });
        if (p[3] != null) htmlEl("div", "t", p[3].toFixed(1) + " C", t);
      }, box.left + px * box.width / f.W, box.top + f.m.t + 30);
    }
    function nearest(evt) {
      var box = f.svg.getBoundingClientRect();
      var t = data.from + ((evt.clientX - box.left) * f.W / box.width - f.m.l) / (f.W - f.m.l - f.m.r) * (data.to - data.from);
      var best = 0;
      pts.forEach(function (p, i) { if (Math.abs(p[0] - t) < Math.abs(pts[best][0] - t)) best = i; });
      return best;
    }
    function leave() { hair.setAttribute("visibility", "hidden"); hideTip(); }
    f.svg.addEventListener("pointermove", function (e) { show(nearest(e)); });
    f.svg.addEventListener("pointerleave", leave);
    f.svg.addEventListener("blur", leave);
    f.svg.addEventListener("keydown", function (e) {
      if (e.key === "ArrowLeft") { show(current < 0 ? pts.length - 1 : current - 1); e.preventDefault(); }
      if (e.key === "ArrowRight") { show(current + 1); e.preventDefault(); }
    });

    tableView(fig, ["Time", "Receive dBm", "Transmit dBm", "Temp C"], pts.map(function (p) {
      return [stamp(p[0], true), p[1] == null ? "" : p[1].toFixed(2), p[2] == null ? "" : p[2].toFixed(2),
              p[3] == null ? "" : p[3].toFixed(1)];
    }));
  }

  // ---- column chart: new errors per time bucket for one port ----
  function errorChart(fig, item, data) {
    var sub = caption(fig, item);
    var pts = item.points, total = 0, peak = 1;
    pts.forEach(function (p) { total += p[1] + p[2]; peak = Math.max(peak, p[1] + p[2]); });
    var minutes = Math.round(data.bucket_ms / 60000);
    htmlEl("span", null, total.toLocaleString() + " new errors, in " +
      (minutes >= 60 ? (minutes / 60) + " hour" : minutes + " minute") + " steps", sub);

    var top = niceTicks(0, peak, 3).pop();
    if (top < peak) top = peak;
    var f = frame(fig, { from: data.from, to: data.to, label: item.port + " new errors over time" },
                  0, top, compact);
    var slot = (f.W - f.m.l - f.m.r) / ((data.to - data.from) / data.bucket_ms);
    var w = Math.max(2, Math.min(24, slot - 2));
    var base = f.H - f.m.b, color = cssVar("--err");
    var bars = pts.map(function (p) {
      var cx = f.x(p[0] + data.bucket_ms / 2), h = Math.max(1, base - f.y(p[1] + p[2]));
      var r = Math.min(4, w / 2, h);
      var x0 = cx - w / 2, x1 = cx + w / 2, yTop = base - h;
      // rounded at the data end, square at the baseline
      var d = "M" + x0 + " " + base + "V" + (yTop + r) + "Q" + x0 + " " + yTop + " " + (x0 + r) + " " + yTop +
              "H" + (x1 - r) + "Q" + x1 + " " + yTop + " " + x1 + " " + (yTop + r) + "V" + base + "Z";
      return { node: svgEl("path", { d: d, fill: color }, f.svg), cx: cx, p: p };
    });

    var current = -1;
    function show(i) {
      if (!bars.length) return;
      current = Math.max(0, Math.min(bars.length - 1, i));
      bars.forEach(function (b, j) { b.node.setAttribute("opacity", j === current ? 1 : 0.45); });
      var b = bars[current], box = f.svg.getBoundingClientRect();
      showTip(function (t) {
        htmlEl("div", "t", stamp(b.p[0], f.longRange) + " to " + clock(b.p[0] + data.bucket_ms), t);
        var row = htmlEl("div", null, null, t);
        htmlEl("b", null, (b.p[1] + b.p[2]).toLocaleString(), row);
        row.appendChild(document.createTextNode("new errors"));
        htmlEl("div", "t", "receive " + b.p[1].toLocaleString() + ", transmit " + b.p[2].toLocaleString(), t);
      }, box.left + b.cx * box.width / f.W, box.top + f.m.t + 30);
    }
    function nearest(evt) {
      var box = f.svg.getBoundingClientRect(), px = (evt.clientX - box.left) * f.W / box.width, best = 0;
      bars.forEach(function (b, i) { if (Math.abs(b.cx - px) < Math.abs(bars[best].cx - px)) best = i; });
      return best;
    }
    function leave() { bars.forEach(function (b) { b.node.removeAttribute("opacity"); }); hideTip(); }
    f.svg.addEventListener("pointermove", function (e) { show(nearest(e)); });
    f.svg.addEventListener("pointerleave", leave);
    f.svg.addEventListener("blur", leave);
    f.svg.addEventListener("keydown", function (e) {
      if (e.key === "ArrowLeft") { show(current < 0 ? bars.length - 1 : current - 1); e.preventDefault(); }
      if (e.key === "ArrowRight") { show(current + 1); e.preventDefault(); }
    });

    tableView(fig, ["From", "Receive errors", "Transmit errors"], pts.map(function (p) {
      return [stamp(p[0], true), p[1].toLocaleString(), p[2].toLocaleString()];
    }));
  }

  function render(data, opticRoot, errorRoot) {
    hideTip();
    // Keep "Show as table" open across a redraw (resize or live update).
    var open = {};
    [opticRoot, errorRoot].forEach(function (root) {
      root.querySelectorAll("figure[data-key]").forEach(function (f) {
        var d = f.querySelector("details");
        if (d && d.open) open[f.getAttribute("data-key")] = true;
      });
    });
    opticRoot.textContent = ""; errorRoot.textContent = "";
    if (!data.optics.length) htmlEl("p", "empty", "No optical readings in this period.", opticRoot);
    if (!data.errors.length) htmlEl("p", "empty", "No new errors in this period.", errorRoot);
    // Add every figure first so the grid settles, then draw each chart at its real width.
    var jobs = [];
    function figure(root, key) {
      var f = htmlEl("figure", "chart", null, root);
      f.setAttribute("data-key", key);
      return f;
    }
    data.optics.forEach(function (item) { jobs.push([opticChart, figure(opticRoot, "o:" + item.port), item]); });
    data.errors.forEach(function (item) { jobs.push([errorChart, figure(errorRoot, "e:" + item.port), item]); });
    jobs.forEach(function (job) {
      job[0](job[1], job[2], data);
      var d = job[1].querySelector("details");
      if (d && open[job[1].getAttribute("data-key")]) d.open = true;
    });
    if (data.error_ports > data.errors.length) {
      htmlEl("p", "hint", "Showing the " + data.errors.length + " ports with the most errors, of " +
             data.error_ports + ". The table below lists every port.", errorRoot);
    }
  }

  // The latest data drawn, redrawn on resize. One listener for the page's life.
  var current = null, resizeTimer;
  window.addEventListener("resize", function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () {
      if (current) render(current.data, current.opticRoot, current.errorRoot);
    }, 150);
  });

  // quiet: a background refresh. On failure it keeps the charts already
  // drawn (the footer says live updates are paused) instead of a notice.
  function loadHistory(url, opticRoot, errorRoot, quiet) {
    fetch(url, { credentials: "same-origin", cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (data) {
      current = { data: data, opticRoot: opticRoot, errorRoot: errorRoot };
      render(data, opticRoot, errorRoot);
    }).catch(function (err) {
      if (quiet && current) return;
      opticRoot.textContent = "";
      htmlEl("p", "note", "The chart data did not load (" + err.message + "). Reload the page to try again.", opticRoot);
    });
  }

  // <div id="optic-charts" data-history-url="..."> draws itself, and redraws
  // whenever the live update (app.js) brings new data.
  var opticRoot = document.getElementById("optic-charts");
  var errorRoot = document.getElementById("error-charts");
  if (opticRoot && errorRoot && opticRoot.getAttribute("data-history-url")) {
    var url = opticRoot.getAttribute("data-history-url");
    loadHistory(url, opticRoot, errorRoot, false);
    document.addEventListener("portpatrol:updated", function () {
      loadHistory(url, opticRoot, errorRoot, true);
    });
  }

  return { loadHistory: loadHistory };
})();
