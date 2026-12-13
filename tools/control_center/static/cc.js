/* Box2 Control Center. Progressive enhancement: every control is a plain form and works without this file
   (except uploads). With it: the live bar and every [data-live] value update every 2 s; controls answer at
   once ("Sent"), then say whether the running broadcast confirmed the change; long actions show "Working". */
(function () {
  "use strict";

  var meta = document.querySelector("meta[name=csrf]");
  var csrf = meta ? meta.getAttribute("content") : "";
  var last = null;

  function get(obj, path) {
    var cur = obj;
    path.split(".").forEach(function (p) { cur = (cur && typeof cur === "object") ? cur[p] : undefined; });
    return cur;
  }
  function fmt(v) {
    if (v === true) { return "yes"; }
    if (v === false) { return "no"; }
    if (v === null || v === undefined || v === "") { return "unknown"; }
    if (typeof v === "number") { return String(Math.round(v * 10) / 10); }
    if (typeof v === "object") { return JSON.stringify(v); }
    return String(v);
  }

  // ---------------------------------------------------------------------------------------- live values
  function apply(snap) {
    document.querySelectorAll("[data-live]").forEach(function (el) {
      var text = fmt(get(snap, el.getAttribute("data-live")));
      if (el.textContent !== text) { el.textContent = text; }
    });
    document.querySelectorAll("[data-live-class]").forEach(function (el) {
      var v = get(snap, el.getAttribute("data-live-class"));
      el.className = (el.getAttribute("data-class-prefix") || "") + (v === undefined || v === null ? "" : v);
    });
    renderChanges(snap.changes);
    document.body.classList.remove("stale");
    document.body.classList.toggle("stream-old", !get(snap, "stream.fresh"));
    var lost = document.getElementById("live-lost");
    if (lost) { lost.hidden = true; }
  }
  // Requested versus observed (Overview): the server works out each outcome; this only redraws the rows.
  function renderChanges(items) {
    var body = document.getElementById("changes-body");
    if (!body || !items) { return; }
    var rows = document.createDocumentFragment();
    if (!items.length) {
      var tr0 = document.createElement("tr"), td0 = document.createElement("td");
      td0.colSpan = 4; td0.textContent = "Nothing asked for since the Control Center started.";
      tr0.appendChild(td0); rows.appendChild(tr0);
    }
    items.forEach(function (c) {
      var tr = document.createElement("tr");
      var d = new Date((c.requested_at || 0) * 1000);
      var cells = [d.toTimeString().slice(0, 8), c.label, null, c.state === "not reported" ? "-" : fmt(c.observed)];
      cells.forEach(function (text) {
        var td = document.createElement("td");
        if (text === null) {
          var s = document.createElement("span");
          s.className = "st st-" + String(c.state).replace(/ /g, "-");
          s.textContent = c.state;
          td.appendChild(s);
        } else { td.textContent = text; }
        tr.appendChild(td);
      });
      rows.appendChild(tr);
    });
    body.replaceChildren(rows);
  }

  function fetchLive() {
    return fetch("/api/live", { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) {
        if (r.status === 401) { window.location = "/login"; throw new Error("signed out"); }
        if (!r.ok) { throw new Error("status " + r.status); }
        return r.json();
      });
  }
  function poll() {
    fetchLive().then(function (s) { last = s; apply(s); }).catch(function () {
      document.body.classList.add("stale");
      var lost = document.getElementById("live-lost");
      if (lost) { lost.hidden = false; }
    });
  }
  if (csrf) { setInterval(poll, 2000); }

  // ---------------------------------------------------------------------------------------- toasts
  var box = document.getElementById("toasts");
  function toast(kind, text) {
    if (!box) { return null; }
    var t = document.createElement("div");
    t.setAttribute("role", kind === "error" ? "alert" : "status");
    var p = document.createElement("div");
    t.appendChild(p);
    var close = document.createElement("button");
    close.type = "button";
    close.textContent = "Dismiss";
    close.addEventListener("click", function () { t.remove(); });
    t.appendChild(close);
    box.appendChild(t);
    update(t, kind, text);
    return t;
  }
  function update(t, kind, text) {
    if (!t) { return; }
    t.className = "toast " + kind;
    t.firstChild.textContent = text;
    if (kind === "ok") { setTimeout(function () { t.remove(); }, 8000); }
  }

  // ---------------------------------------------------------------------------------------- confirmations
  if (!document.body.hasAttribute("data-installed-js")) {   // the Director Console's own script does it there
    document.querySelectorAll("form[data-confirm]").forEach(function (form) {
      form.addEventListener("submit", function (ev) {
        if (!window.confirm(form.getAttribute("data-confirm"))) { ev.preventDefault(); ev.stopImmediatePropagation(); }
      });
    });
  }

  // ---------------------------------------------------------------------------------------- async controls
  function confirmLoop(t, label, e) {
    var start = Date.now();
    var check = function () {
      fetchLive().then(function (s) {
        last = s; apply(s);
        var v = get(s, e.field);
        var done = ("equals" in e) ? v === e.equals : (v !== undefined && v !== null && v !== "" && v !== e.from);
        if (done) {
          update(t, "ok", label + ": confirmed by the broadcast (" + fmt(v) + ").");
        } else if (Date.now() - start > e.within_s * 1000) {
          update(t, "warn", label + ": requested, but NOT confirmed after " + e.within_s + " s. The broadcast " +
                 "reports " + fmt(v) + ". Is the stream service running?");
        } else { setTimeout(check, 1000); }
      }).catch(function () { setTimeout(check, 1500); });
    };
    setTimeout(check, 800);
  }
  function send(form) {
    var button = form.querySelector("button[type=submit], button:not([type])");
    var label = button ? button.textContent : "Request";
    var t = toast("pending", label + ": sending...");
    if (button) { button.disabled = true; }
    fetch(form.action, {
      method: "POST", credentials: "same-origin",
      headers: { "Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": csrf },
      body: new URLSearchParams(new FormData(form))
    }).then(function (r) {
      if (r.status === 401) { window.location = "/login"; throw new Error("signed out"); }
      return r.json();
    }).then(function (j) {
      if (!j.ok) { update(t, "error", j.message || "Refused."); return; }
      if (j.expect) {
        update(t, "pending", j.message + "\nRequested. Waiting for the broadcast to confirm...");
        confirmLoop(t, j.expect.label || label, j.expect);
      } else { update(t, "ok", j.message); }
      if (j.refresh) { setTimeout(function () { window.location.reload(); }, 700); }
    }).catch(function () {
      update(t, "error", label + ": no answer from the Jetson. It may not have been sent; check before trying again.");
    }).then(function () { if (button) { button.disabled = false; } });
  }
  document.querySelectorAll("form[data-async]").forEach(function (form) {
    form.addEventListener("submit", function (ev) {
      if (ev.defaultPrevented) { return; }
      ev.preventDefault();
      send(form);
    });
  });

  // Plain forms (the Director Console's actions can take up to 8 s while the broadcast confirms).
  document.querySelectorAll("form[method=post]:not([data-async])").forEach(function (form) {
    form.addEventListener("submit", function (ev) {
      if (ev.defaultPrevented) { return; }
      var b = form.querySelector("button[type=submit], button:not([type])");
      if (b) { b.setAttribute("data-label", b.textContent); b.textContent = "Working..."; b.disabled = true; }
    });
  });
  window.addEventListener("pageshow", function () {
    document.querySelectorAll("button[data-label]").forEach(function (b) {
      b.textContent = b.getAttribute("data-label"); b.disabled = false; b.removeAttribute("data-label");
    });
  });

  // ---------------------------------------------------------------------------------------- preview
  // One still every 5 s, only while this tab is visible (a hidden tab costs the Jetson nothing).
  var pimg = document.getElementById("preview-img");
  var pnote = document.getElementById("preview-note");
  function refreshPreview() {
    if (document.visibilityState !== "visible") { return; }
    fetch("/api/preview", { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (pnote) { pnote.textContent = j.message || ""; }
        if (j.ok) { pimg.src = "/preview.jpg?t=" + Date.now(); pimg.hidden = false; } else { pimg.hidden = true; }
      }).catch(function () { if (pnote) { pnote.textContent = "No answer from the Jetson."; } });
  }
  if (pimg && csrf) {
    var every = (parseInt(pimg.getAttribute("data-refresh"), 10) || 5) * 1000;
    setInterval(refreshPreview, every);
    document.addEventListener("visibilitychange", refreshPreview);
  }

  // ---------------------------------------------------------------------------------------- sliders
  document.querySelectorAll("input[type=range][data-out]").forEach(function (r) {
    var out = document.getElementById(r.getAttribute("data-out"));
    r.addEventListener("input", function () { if (out) { out.textContent = r.value; } });
  });

  // ---------------------------------------------------------------------------------------- uploads
  var up = document.querySelector("form[data-upload]");
  if (up) {
    up.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var file = up.querySelector("input[type=file]").files[0];
      var name = up.querySelector("input[name=name]").value.trim();
      var bar = up.querySelector("progress");
      var maxMb = parseInt(up.getAttribute("data-max-mb"), 10) || 0;
      if (!file || !name) { return; }
      if (maxMb && file.size > maxMb * 1024 * 1024) { toast("error", "That file is over the " + maxMb + " MB limit."); return; }
      var t = toast("pending", "Uploading " + Math.round(file.size / 1e6) + " MB...");
      var xhr = new XMLHttpRequest();
      xhr.open("PUT", up.getAttribute("data-upload") + "?name=" + encodeURIComponent(name));
      xhr.setRequestHeader("Content-Type", "application/zip");
      xhr.setRequestHeader("X-CSRF-Token", csrf);
      xhr.setRequestHeader("Accept", "application/json");
      bar.hidden = false;
      xhr.upload.onprogress = function (e) {
        if (e.lengthComputable) {
          bar.value = Math.round(100 * e.loaded / e.total);
          update(t, "pending", "Uploading: " + bar.value + "%" + (bar.value === 100 ? ". Checking and unpacking..." : ""));
        }
      };
      xhr.onload = function () {
        var j = {};
        try { j = JSON.parse(xhr.responseText); } catch (e) { j = { ok: false, message: "Upload failed (" + xhr.status + ")." }; }
        update(t, j.ok ? "ok" : "error", j.message || "Upload failed.");
        if (j.ok) { setTimeout(function () { window.location.reload(); }, 900); }
      };
      xhr.onerror = function () { update(t, "error", "The upload did not reach the Jetson."); };
      xhr.send(file);
    });
  }
})();
