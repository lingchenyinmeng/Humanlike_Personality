/* 人格面板（复用类人记忆的样式底座） */
(function () {
  "use strict";

  var PREFIX = "/page";
  var api = null;

  function $(id) { return document.getElementById(id); }
  function each(list, fn) { Array.prototype.forEach.call(list || [], fn); }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  async function call(path, params) {
    // 桥接：路径和参数分开传（拼成 ?a=b 会被判成非法 endpoint）
    if (api && api.apiGet) return await api.apiGet(PREFIX + path, params || {});
    var qs = "";
    if (params) {
      var parts = [];
      for (var k in params) {
        if (params[k] === undefined || params[k] === null || params[k] === "") continue;
        parts.push(encodeURIComponent(k) + "=" + encodeURIComponent(params[k]));
      }
      if (parts.length) qs = "?" + parts.join("&");
    }
    var r = await fetch(PREFIX + path + qs);
    var d = await r.json();
    if (d && d.status === "ok") return d.data;
    throw new Error((d && d.message) || "请求失败");
  }

  async function post(path, body) {
    if (!api || !api.apiPost) throw new Error("桥接不支持 POST");
    return await api.apiPost(PREFIX + path, body || {});
  }

  function bar(v, max) {
    var pct = Math.max(0, Math.min(100, (Number(v || 0) / (max || 100)) * 100));
    return '<div class="bar"><i style="width:' + pct.toFixed(1) + '%"></i></div>';
  }

  function renderStats(d) {
    var p = d.personality || {};
    var st = d.stats || {};
    var cards = [
      ["人格版本", "v" + (p.version || 0), p.changed_by || ""],
      ["快照数", st.snapshots || 0, ""],
      ["评价人数", st.ratings || 0, ""],
      ["情绪记录", st.moods || 0, ""]
    ];
    $("stats").innerHTML = cards.map(function (c) {
      return '<div class="stat"><div class="k">' + c[0] + '</div><div class="v">' + c[1] +
        (c[2] ? '<small>' + esc(c[2]) + '</small>' : '') + '</div></div>';
    }).join("");
    $("verHint").textContent = p.version
      ? "v" + p.version + " · " + (p.created_text || "")
      : "还没有人格画像";
  }

  function driveItem(d) {
    var pct = Math.round(Number(d.weight || 0) * 100);
    return '<div class="drive">' +
      '<div class="drive-top"><b>' + esc(d.name) + '</b><span class="muted">' + pct + '%</span></div>' +
      bar(pct, 100) +
      (d.reason ? '<div class="muted small">' + esc(d.reason) + '</div>' : '') +
      (d.wants ? '<div class="wants">想弄明白：' + esc(d.wants) + '</div>' : '') +
      '</div>';
  }

  function renderDrives(d) {
    var internal = d.internal || [];
    var external = d.external || [];
    $("internalList").innerHTML = internal.length
      ? internal.map(driveItem).join("") : '<div class="empty">暂时没有内驱</div>';
    $("externalList").innerHTML = external.length
      ? external.map(driveItem).join("") : '<div class="empty">暂时没有外驱</div>';
    var by = d.by === "llm" ? "模型推的" : d.by === "rule" ? "规则推的" : "";
    $("driveHint").textContent = by ? "（" + by + "）" : "";
  }

  function renderPersona(p) {
    if (!p || !p.version) {
      $("personaBox").innerHTML = '<div class="empty">还没有人格，等演化攒够记忆</div>';
      return;
    }
    var t = p.traits || {};
    var a = p.adaptations || {};
    var rows = [
      ["大五", "开放 " + (t.openness || 0) + " / 尽责 " + (t.conscientiousness || 0) +
        " / 外向 " + (t.extraversion || 0) + " / 宜人 " + (t.agreeableness || 0) +
        " / 神经质 " + (t.neuroticism || 0)],
      ["价值观", (a.values || []).join("、") || "-"],
      ["目标", (a.goals || []).join("、") || "-"],
      ["应对方式", a.coping || "-"],
      ["依恋", a.attachment_style || "-"],
      ["自我叙事", p.narrative || "-"],
      ["这次为什么变", (p.reason || "-") + "（" + (p.changed_by || "?") + "）"]
    ];
    $("personaBox").innerHTML = rows.map(function (r) {
      return '<div class="row"><div class="k">' + r[0] + '</div><div class="v">' + esc(r[1]) + '</div></div>';
    }).join("");
  }

  function renderRatings(d) {
    var items = (d && d.items) || [];
    if (!items.length) {
      $("ratingsBox").innerHTML = '<div class="empty">还没有评价</div>';
      return;
    }
    $("ratingsBox").innerHTML = items.map(function (r) {
      return '<div class="rating">' +
        '<div class="rating-top"><b>' + esc(r.name) + '</b>' +
        '<span class="muted">亲近 ' + (r.warmth != null ? r.warmth : "-") +
        " · 信任 " + (r.trust != null ? r.trust : "-") +
        " · 熟 " + (r.familiarity != null ? r.familiarity : "-") + '</span></div>' +
        (r.note ? '<div class="muted small">' + esc(r.note) + '</div>' : '') +
        '</div>';
    }).join("");
  }

  function renderHistory(d) {
    var items = (d && d.items) || [];
    if (!items.length) {
      $("historyBox").innerHTML = '<div class="empty">还没有历史</div>';
      return;
    }
    $("historyBox").innerHTML = items.map(function (r) {
      return '<div class="hist"><span class="tag">v' + r.version + '</span>' +
        '<span class="muted">' + esc(r.text) + '</span>' +
        '<span class="hist-reason">' + esc(r.reason || "") + '</span></div>';
    }).join("");
  }

  async function load() {
    $("footHint").textContent = "加载中…";
    try {
      var d = await call("/overview");
      renderStats(d);
      try {
        var me = await call("/self");
        if (me && me.identity) {
          $("verHint").textContent = $("verHint").textContent + "｜" + me.identity;
        }
      } catch (e) { /* 没有自我模型就不显示 */ }
      renderDrives(d.drives || {});
      renderPersona(d.personality);
      var r = await call("/ratings");
      renderRatings(r);
      var h = await call("/history");
      renderHistory(h);
      $("footHint").textContent = "共 " + ((h.items || []).length) + " 条历史";
    } catch (e) {
      $("footHint").textContent = "加载失败：" + e.message;
    }
  }

  async function refreshDrives() {
    var btn = $("refreshDrives");
    btn.disabled = true;
    $("driveHint").textContent = "推中…";
    try {
      var d = await post("/drives/refresh");
      renderDrives(d || {});
    } catch (e) {
      $("driveHint").textContent = "失败：" + e.message;
    } finally {
      btn.disabled = false;
    }
  }

  (function bind() {
    var tries = 0;
    var t = setInterval(function () {
      if (window.AstrBotPluginPage) {
        api = window.AstrBotPluginPage;
        clearInterval(t);
        load();
      } else if (++tries > 40) {
        clearInterval(t);
        load();
      }
    }, 100);
    $("refreshBtn").addEventListener("click", load);
    $("refreshDrives").addEventListener("click", refreshDrives);
  })();
})();
