(function () {
  var node = document.getElementById("pf-chart-data");
  if (!node) { return; }
  var data = JSON.parse(node.textContent);
  var font = getComputedStyle(document.body).fontFamily;
  var motion = (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) ? 0 : 250;
  var nf = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });
  function rupees(v) { return "\u20B9" + nf.format(v); }
  function trim(n) { return String(Math.round(n * 100) / 100); }
  function short(v) {
    if (v >= 100000) { return trim(v / 100000) + "L"; }
    if (v >= 1000) { return trim(v / 1000) + "K"; }
    return String(v);
  }

  // Confirmation popup (re-opens after 4 hours or when the list of payments changes).
  var dialog = document.getElementById("pf-popup");
  if (dialog && typeof dialog.showModal === "function") {
    var ids = dialog.getAttribute("data-ids");
    var seen = null;
    try { seen = JSON.parse(sessionStorage.getItem("pfms-popup") || "null"); } catch (e) { seen = null; }
    if (!seen || seen.ids !== ids || Date.now() - seen.at > 4 * 3600 * 1000) { dialog.showModal(); }
    dialog.addEventListener("close", function () {
      try { sessionStorage.setItem("pfms-popup", JSON.stringify({ ids: ids, at: Date.now() })); } catch (e) { /* ignore */ }
    });
    dialog.querySelectorAll("[data-close]").forEach(function (b) { b.addEventListener("click", function () { dialog.close(); }); });
  }

  var state = { date: "all", show: { paid: true, needs: true, upcoming: true } };
  var groups = document.querySelectorAll("[data-group]");
  function applyDetails() {
    groups.forEach(function (group) {
      var dateOk = state.date === "all" || group.getAttribute("data-group") === state.date;
      var any = false;
      group.querySelectorAll("[data-buckets]").forEach(function (item) {
        var b = item.getAttribute("data-buckets").split(" ");
        var visible = b.indexOf("always") !== -1 || b.some(function (k) { return state.show[k]; });
        item.hidden = !visible;
        if (visible) { any = true; }
      });
      group.hidden = !(dateOk && any);
    });
  }

  var timeline = null;
  var canvas = document.getElementById("pf-timeline");
  if (canvas) {
    if (typeof window.Chart === "undefined") {
      var fb = document.getElementById("pf-chart-fallback");
      if (fb) { fb.hidden = false; }
      canvas.parentNode.hidden = true;
    } else {
      var keys = ["paid", "needs", "upcoming"];
      var colors = { paid: "#15803D", needs: "#DC2626", upcoming: "#D97706" };
      var labels = data.days.map(function (d) { return d.label; });
      var series = function (key) {
        return data.days.map(function (d) { return state.date === "all" || state.date === d.date ? d[key] : 0; });
      };
      var track = {
        id: "track",
        beforeDatasetsDraw: function (chart) {
          var ctx = chart.ctx, area = chart.chartArea, x = chart.scales.x;
          var cat = x.width / labels.length;
          var w = Math.min(cat * 0.6, 44);
          ctx.save();
          ctx.fillStyle = "#EEF0F3";
          labels.forEach(function (_l, i) {
            var d = data.days[i];
            if ((state.date !== "all" && state.date !== d.date) || (d.unknown && !d.total)) { return; }
            var cx = x.getPixelForValue(i);
            ctx.beginPath();
            if (ctx.roundRect) { ctx.roundRect(cx - w / 2, area.top, w, area.bottom - area.top, 10); }
            else { ctx.rect(cx - w / 2, area.top, w, area.bottom - area.top); }
            ctx.fill();
          });
          ctx.restore();
        }
      };
      var barLabels = {
        id: "barAmounts",
        afterDatasetsDraw: function (chart) {
          var ctx = chart.ctx, area = chart.chartArea, x = chart.scales.x, y = chart.scales.y;
          var spacing = x.width / labels.length;
          ctx.save();
          ctx.fillStyle = "#334155";
          ctx.textAlign = "center";
          ctx.textBaseline = "bottom";
          ctx.font = "600 11px " + font;
          data.days.forEach(function (d, i) {
            if (state.date !== "all" && state.date !== d.date) { return; }
            var value = keys.reduce(function (sum, key) { return sum + (state.show[key] ? d[key] : 0); }, 0);
            if (!value && d.total && !d.unknown) { return; }
            var label = (value || !d.unknown ? rupees(value) : "") + (d.unknown ? (value ? " + ?" : "?") : "");
            if (ctx.measureText(label).width > spacing - 4 && value) {
              label = "₹" + short(value) + (d.unknown ? "+?" : "");
            }
            // Exact amounts always remain in the accessible details list.
            if (ctx.measureText(label).width > spacing - 2 && state.date === "all") { return; }
            var cx = x.getPixelForValue(i);
            var cy = Math.max(area.top - 2, y.getPixelForValue(value) - 4);
            ctx.fillText(label, cx, cy);
          });
          ctx.restore();
        }
      };
      timeline = new Chart(canvas, {
        type: "bar",
        data: {
          labels: labels,
          datasets: keys.map(function (key) {
            return { label: data.labels[key], data: series(key), backgroundColor: colors[key], borderRadius: 8,
                     borderSkipped: false, barPercentage: 0.6, categoryPercentage: 1, maxBarThickness: 44 };
          })
        },
        options: {
          responsive: true, maintainAspectRatio: false, animation: { duration: motion }, layout: { padding: { top: 18 } },
          scales: {
            x: { stacked: true, grid: { display: false }, ticks: { color: "#64748B", font: { family: font } } },
            y: { stacked: true, min: 0, max: data.axisMax, border: { display: false }, grid: { color: "#EEF0F3" },
                 ticks: { stepSize: data.step, color: "#64748B", font: { family: font }, callback: function (v) { return short(v); } } }
          },
          plugins: {
            legend: { display: false },
            tooltip: { callbacks: { label: function (c) { return c.dataset.label + ": " + rupees(c.raw); } } }
          }
        },
        plugins: [track, barLabels]
      });
    }
  }

  function refresh() {
    if (timeline) {
      ["paid", "needs", "upcoming"].forEach(function (key, i) {
        timeline.data.datasets[i].data = data.days.map(function (d) { return state.date === "all" || state.date === d.date ? d[key] : 0; });
        timeline.setDatasetVisibility(i, state.show[key]);
      });
      timeline.update();
    }
    applyDetails();
  }

  document.querySelectorAll("[data-filter]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var key = btn.getAttribute("data-filter");
      state.show[key] = !state.show[key];
      btn.classList.toggle("active", state.show[key]);
      btn.setAttribute("aria-pressed", state.show[key] ? "true" : "false");
      refresh();
    });
  });
  var dateButtons = document.querySelectorAll("[data-date]");
  dateButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      state.date = btn.getAttribute("data-date");
      dateButtons.forEach(function (other) {
        var on = other === btn;
        other.classList.toggle("active", on);
        other.setAttribute("aria-pressed", on ? "true" : "false");
      });
      refresh();
    });
  });
  applyDetails();

  // Category doughnut
  var dcanvas = document.getElementById("pf-doughnut");
  if (dcanvas && typeof window.Chart !== "undefined" && data.categories.length) {
    var cats = data.categories;
    var rows = document.querySelectorAll("[data-cat-index]");
    var doughnut;
    var elevate = {
      id: "elevate",
      beforeDatasetDraw: function (chart) {
        var ctx = chart.ctx; ctx.save();
        ctx.shadowColor = "rgba(32, 38, 36, .30)"; ctx.shadowBlur = 18; ctx.shadowOffsetY = 10;
      },
      afterDatasetDraw: function (chart) { chart.ctx.restore(); }
    };
    var inside = {
      id: "arcLabels",
      afterDatasetsDraw: function (chart) {
        var ctx = chart.ctx, meta = chart.getDatasetMeta(0);
        ctx.save(); ctx.textAlign = "center"; ctx.textBaseline = "middle";
        meta.data.forEach(function (arc, i) {
          var c = cats[i];
          if (c.share < 0.12) { return; }  // small segments: see tooltip and the list below
          var p = arc.tooltipPosition(), lines = [c.name, c.percent + "%"];
          if (c.share >= 0.2) { lines.splice(1, 0, "\u20B9" + short(c.amount)); }
          ctx.fillStyle = c.text; ctx.font = "700 11px " + font;
          var y = p.y - ((lines.length - 1) * 7);
          lines.forEach(function (line, k) { ctx.fillText(line, p.x, y + k * 14); });
        });
        ctx.restore();
      }
    };
    var center = {
      id: "centerText",
      afterDraw: function (chart) {
        var arc = chart.getDatasetMeta(0).data[0]; if (!arc) { return; }
        var ctx = chart.ctx; ctx.save(); ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillStyle = "#64748B"; ctx.font = "600 12px " + font; ctx.fillText(data.labels.total, arc.x, arc.y - 14);
        ctx.fillStyle = "#202624"; ctx.font = "800 20px " + font; ctx.fillText(data.totalLabel, arc.x, arc.y + 10);
        ctx.restore();
      }
    };
    doughnut = new Chart(dcanvas, {
      type: "doughnut",
      data: { labels: cats.map(function (c) { return c.name; }),
              datasets: [{ data: cats.map(function (c) { return c.amount; }), backgroundColor: cats.map(function (c) { return c.color; }),
                           borderColor: "#FFFFFF", borderWidth: 3, hoverOffset: 8 }] },
      options: {
        responsive: true, maintainAspectRatio: false, cutout: "58%", layout: { padding: 14 }, animation: { duration: motion },
        plugins: { legend: { display: false },
                   tooltip: { callbacks: { label: function (c) { var k = cats[c.dataIndex]; return c.label + ": " + rupees(k.amount) + " (" + k.percent + "%)"; } } } },
        onHover: function (_e, active) {
          var idx = active.length ? active[0].index : -1;
          rows.forEach(function (r, k) { r.classList.toggle("is-active", k === idx); });
        }
      },
      plugins: [elevate, inside, center]
    });
    function highlight(i) {
      var els = i === null ? [] : [{ datasetIndex: 0, index: i }];
      doughnut.setActiveElements(els);
      doughnut.tooltip.setActiveElements(els, { x: doughnut.width / 2, y: doughnut.height / 2 });
      doughnut.update();
      rows.forEach(function (r, k) { r.classList.toggle("is-active", k === i); });
    }
    rows.forEach(function (row, i) {
      row.addEventListener("mouseenter", function () { highlight(i); });
      row.addEventListener("focus", function () { highlight(i); });
      row.addEventListener("mouseleave", function () { highlight(null); });
      row.addEventListener("blur", function () { highlight(null); });
    });
  }
})();
