/* BOX2 Director Console. Progressive enhancement only: every control also works without this file. */
(function () {
  "use strict";

  function hms(seconds) {
    seconds = Math.max(0, Math.floor(seconds));
    var h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = seconds % 60;
    var mm = h ? String(m).padStart(2, "0") : String(m);
    return (h ? h + ":" : "") + mm + ":" + String(s).padStart(2, "0");
  }

  // Confirmation for destructive or public actions.
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (ev) {
      if (!window.confirm(form.getAttribute("data-confirm"))) { ev.preventDefault(); }
    });
  });

  // Live status on the dashboard.
  var status = document.querySelector("[data-poll]");
  if (status) {
    var timers = { elapsed: null, remaining: null, at: Date.now() };
    var sessionId = (document.querySelector("#active a") || {}).textContent || "";
    ["elapsed", "remaining"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) { timers[id] = parseFloat(el.getAttribute("data-seconds")); }
    });
    var set = function (id, text) { var el = document.getElementById(id); if (el) { el.textContent = text; } };
    var tick = function () {
      var dt = (Date.now() - timers.at) / 1000;
      if (timers.elapsed !== null) { set("elapsed", hms(timers.elapsed + dt)); }
      if (timers.remaining !== null) { set("remaining", hms(timers.remaining - dt)); }
    };
    var poll = function () {
      fetch(status.getAttribute("data-poll"), { credentials: "same-origin", headers: { "Accept": "application/json" } })
        .then(function (r) { if (r.status === 401) { window.location = "/login"; } return r.json(); })
        .then(function (st) {
          var s = st.session;
          if ((s ? s.id : "") !== sessionId) { window.location.reload(); return; }
          status.className = "status air-" + st.air_class;
          set("on-air", st.on_air_text);
          set("mode-label", st.mode_label);
          set("mode-reason", st.reason);
          set("room-video", st.authorities.room_video ? "yes" : "no");
          set("room-audio", st.authorities.room_audio ? "yes" : "no");
          set("recording", st.recording_text);
          set("transcript", s ? s.transcript_state : "-");
          set("service", st.service_running ? "running" : "NOT running");
          set("disk", st.disk_free_gb + " GB");
          set("now", st.now_local);
          set("show-verdict", st.show_text || "");
          if (s) {
            timers.elapsed = s.elapsed_s;
            timers.remaining = (s.remaining_s === null || s.remaining_s === undefined) ? null : s.remaining_s;
            timers.at = Date.now();
            set("recorded", hms(s.recorded_s));
          }
        })
        .catch(function () { set("service", "console cannot reach the device"); });
    };
    setInterval(tick, 1000);
    setInterval(poll, 2000);
  }

  // Session review: a continuous timeline over the media segments.
  var player = document.getElementById("player");
  if (player) {
    var sid = player.getAttribute("data-sid");
    var segs = JSON.parse(player.getAttribute("data-segments") || "[]");
    var current = 0;
    var sessionTime = function () { return segs.length ? segs[current].offset + player.currentTime : 0; };
    var load = function (index, at, play) {
      current = index;
      var go = function () { player.currentTime = Math.max(0, at); if (play) { player.play().catch(function () {}); } };
      var want = "/media/" + sid + "/" + segs[index].seq;
      if (player.getAttribute("src") !== want) {
        player.setAttribute("src", want);
        player.addEventListener("loadedmetadata", go, { once: true });
        player.load();
      } else { go(); }
    };
    var seek = function (t) {
      if (!segs.length) { return; }
      var index = 0;
      for (var i = 0; i < segs.length; i++) { if (segs[i].offset <= t + 0.05) { index = i; } }
      load(index, t - segs[index].offset, true);
    };
    player.addEventListener("timeupdate", function () {
      var el = document.getElementById("session-time");
      if (el) { el.textContent = hms(sessionTime()); }
    });
    player.addEventListener("ended", function () { if (current + 1 < segs.length) { load(current + 1, 0, true); } });
    document.querySelectorAll("[data-seek]").forEach(function (a) {
      a.addEventListener("click", function (ev) { ev.preventDefault(); seek(parseFloat(a.getAttribute("data-seek"))); });
    });
    document.querySelectorAll("[data-mark]").forEach(function (b) {
      b.addEventListener("click", function () {
        var input = document.getElementById(b.getAttribute("data-mark"));
        if (input) { input.value = sessionTime().toFixed(1); }
      });
    });
    var m = /^#t=([0-9.]+)$/.exec(window.location.hash);
    if (m) { seek(parseFloat(m[1])); }
  }
})();
