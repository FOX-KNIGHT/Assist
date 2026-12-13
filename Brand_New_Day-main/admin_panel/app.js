/* Guardian admin panel — live location for the assisted user.
 *
 * Consumes the orchestrator's existing telemetry WebSocket. It adds no new backend surface
 * beyond ADMIN-01 (which widened the GPS object already being broadcast), and it is read-only:
 * this panel cannot command the engine, so a compromised or mistaken operator session cannot
 * steer the person it is watching.
 *
 * Two ideas drive the whole file:
 *
 *   1. A position is meaningless without its age. The engine's heartbeat is ~2 s, the phone's
 *      GNSS is slower, and a fix can go stale while the WebSocket stays perfectly healthy —
 *      so "connected" and "current" are tracked and displayed as SEPARATE things. A dot that
 *      keeps rendering confidently from a 40-second-old fix is the failure mode this panel
 *      exists to prevent.
 *   2. Never draw precision the fix does not have. A phone GNSS fix is 3-5 m; the accuracy
 *      circle is always drawn when reported, and its absence is stated rather than hidden.
 */

(function () {
  "use strict";

  var KEY_STORAGE = "guardian.dashboard_key";

  // Fix-age thresholds. A phone GNSS fix at walking pace moves ~1.4 m/s, so ten seconds is
  // already ~14 m of uncertainty on top of the reported accuracy — worth flagging. Past thirty
  // the marker is dimmed, because at that point it is history, not a location.
  var AGE_STALE_S = 10;
  var AGE_DEAD_S = 30;

  // Trail length. Enough to read where someone has been walking, short enough that the map does
  // not turn into a scribble on a long session.
  var TRAIL_MAX = 240;

  var el = {
    gate: document.getElementById("gate"),
    gateForm: document.getElementById("gate-form"),
    gateKey: document.getElementById("gate-key"),
    gateErr: document.getElementById("gate-err"),
    app: document.getElementById("app"),
    linkDot: document.getElementById("link-dot"),
    linkText: document.getElementById("link-text"),
    signout: document.getElementById("btn-signout"),
    follow: document.getElementById("btn-follow"),
    center: document.getElementById("btn-center"),
    banner: document.getElementById("alert-banner"),
    alertTitle: document.getElementById("alert-title"),
    alertDetail: document.getElementById("alert-detail"),
    alertDismiss: document.getElementById("alert-dismiss"),
    mAge: document.getElementById("m-age"),
    mAcc: document.getElementById("m-acc"),
    mSpeed: document.getElementById("m-speed"),
    mBearing: document.getElementById("m-bearing"),
    mCoords: document.getElementById("m-coords"),
    mSource: document.getElementById("m-source"),
    mMotion: document.getElementById("m-motion"),
    mBattery: document.getElementById("m-battery")
  };

  var state = {
    key: null,
    ws: null,
    map: null,
    marker: null,
    halo: null,
    trail: null,
    follow: true,
    lastFix: null,        // { lat, lon, accuracy, bearing, speed, source }
    lastFixAt: null,      // Date.now() when it arrived
    lastMsgAt: null,
    everPlaced: false,
    retry: 0,
    retryTimer: null
  };

  /* ------------------------------------------------------------ helpers */

  function fmtAge(seconds) {
    if (seconds == null) return "—";
    if (seconds < 60) return seconds.toFixed(0) + "s";
    var m = Math.floor(seconds / 60);
    if (m < 60) return m + "m " + (seconds % 60).toFixed(0) + "s";
    return Math.floor(m / 60) + "h " + (m % 60) + "m";
  }

  function compass(deg) {
    var names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
    return names[Math.round(((deg % 360) + 360) % 360 / 45) % 8];
  }

  function setLink(cls, text) {
    el.linkDot.className = "dot " + cls;
    el.linkText.textContent = text;
  }

  /* -------------------------------------------------------------- map */

  function initMap() {
    // Start on a neutral world view rather than a guessed city: an arbitrary default centre
    // reads as a location and is the kind of thing an operator glances at and believes.
    state.map = L.map("map", { zoomControl: false, attributionControl: true })
      .setView([20, 0], 2);

    L.control.zoom({ position: "topright" }).addTo(state.map);

    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
    }).addTo(state.map);

    state.trail = L.polyline([], {
      color: "#43c6dc", weight: 3, opacity: 0.55
    }).addTo(state.map);

    // Dragging the map is an intent to look somewhere else, so it releases follow rather than
    // fighting the operator for control of the viewport on every heartbeat.
    state.map.on("dragstart", function () { setFollow(false); });
  }

  function setFollow(on) {
    state.follow = on;
    el.follow.classList.toggle("chip-active", on);
    el.follow.setAttribute("aria-pressed", String(on));
    el.follow.textContent = on ? "Following" : "Follow";
    if (on && state.lastFix) {
      state.map.panTo([state.lastFix.lat, state.lastFix.lon]);
    }
  }

  function placeFix(fix) {
    var latlng = [fix.lat, fix.lon];

    if (!state.marker) {
      state.marker = L.circleMarker(latlng, {
        radius: 8, weight: 3, color: "#ffffff",
        fillColor: "#43c6dc", fillOpacity: 1
      }).addTo(state.map);
    } else {
      state.marker.setLatLng(latlng);
    }

    // The accuracy circle is the honest part of this map. Drawn only when the phone reported a
    // radius — a missing accuracy is surfaced in the readout as "not reported", never as zero.
    if (fix.accuracy != null) {
      if (!state.halo) {
        state.halo = L.circle(latlng, {
          radius: fix.accuracy, color: "#43c6dc", weight: 1,
          opacity: 0.5, fillColor: "#43c6dc", fillOpacity: 0.12
        }).addTo(state.map);
      } else {
        state.halo.setLatLng(latlng).setRadius(fix.accuracy);
      }
    } else if (state.halo) {
      state.map.removeLayer(state.halo);
      state.halo = null;
    }

    var pts = state.trail.getLatLngs();
    var last = pts[pts.length - 1];
    // Skip duplicate points: the heartbeat repeats the last fix when the phone has not produced
    // a new one, and appending those inflates the trail without adding information.
    if (!last || last.lat !== fix.lat || last.lng !== fix.lon) {
      pts.push(L.latLng(fix.lat, fix.lon));
      if (pts.length > TRAIL_MAX) pts.shift();
      state.trail.setLatLngs(pts);
    }

    if (!state.everPlaced) {
      state.everPlaced = true;
      state.map.setView(latlng, 17);
    } else if (state.follow) {
      state.map.panTo(latlng);
    }
  }

  /* ---------------------------------------------------------- readout */

  function renderAge() {
    if (!state.lastFixAt) {
      el.mAge.textContent = "—";
      el.mAge.parentElement.className = "metric metric-lead is-down";
      return;
    }
    var age = (Date.now() - state.lastFixAt) / 1000;
    el.mAge.textContent = fmtAge(age);

    var cls = "metric metric-lead";
    if (age > AGE_DEAD_S) cls += " is-down";
    else if (age > AGE_STALE_S) cls += " is-stale";
    el.mAge.parentElement.className = cls;

    // Dim the marker once the fix is old enough that it describes where the person WAS. The
    // dot stays on the map — removing it would lose the last known position, which is the one
    // thing an operator most needs when a link goes down.
    if (state.marker) {
      var faded = age > AGE_DEAD_S;
      state.marker.setStyle({ fillOpacity: faded ? 0.35 : 1, opacity: faded ? 0.5 : 1 });
    }
  }

  function renderFix(fix) {
    el.mAcc.textContent = fix.accuracy != null ? fix.accuracy.toFixed(0) + " m" : "n/r";
    el.mSpeed.textContent = fix.speed != null ? fix.speed.toFixed(1) + " m/s" : "n/r";
    el.mBearing.textContent = fix.bearing != null
      ? fix.bearing.toFixed(0) + "° " + compass(fix.bearing) : "n/r";
    el.mCoords.textContent = fix.lat.toFixed(6) + ", " + fix.lon.toFixed(6);
    el.mSource.textContent = fix.source || "unknown";
  }

  /* ------------------------------------------------------- websocket */

  function messageUrl() {
    var proto = location.protocol === "https:" ? "wss:" : "ws:";
    return proto + "//" + location.host + "/ws/telemetry?token=" + encodeURIComponent(state.key);
  }

  function connect() {
    setLink("dot-stale", "Connecting…");
    var ws;
    try {
      ws = new WebSocket(messageUrl());
    } catch (e) {
      scheduleRetry();
      return;
    }
    state.ws = ws;

    ws.onopen = function () {
      state.retry = 0;
      setLink("dot-live", "Connected");
    };

    ws.onmessage = function (ev) {
      state.lastMsgAt = Date.now();
      var msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      handle(msg);
    };

    ws.onclose = function (ev) {
      // 1008 is the server rejecting the token. Retrying with the same bad key would loop
      // forever, so send the operator back to the gate with a reason instead.
      if (ev.code === 1008) {
        signOut("That key was rejected by the engine.");
        return;
      }
      setLink("dot-down", "Disconnected — retrying");
      scheduleRetry();
    };

    ws.onerror = function () { /* onclose always follows; handled there. */ };
  }

  function scheduleRetry() {
    if (state.retryTimer) return;
    // Capped exponential backoff. An operator watching a live location wants reconnection to be
    // quick at first; the cap stops a long outage from hammering the engine.
    var wait = Math.min(1000 * Math.pow(2, state.retry), 15000);
    state.retry += 1;
    state.retryTimer = setTimeout(function () {
      state.retryTimer = null;
      connect();
    }, wait);
  }

  function handle(msg) {
    if (msg.type === "telemetry" && msg.data) {
      var d = msg.data;

      if (d.motion_state) el.mMotion.textContent = d.motion_state;
      if (typeof d.battery === "number") el.mBattery.textContent = d.battery.toFixed(0) + "%";

      // ADMIN-01 forwards the whole fix under `gps`. Fall back to the flat lat/lon keys the
      // governance tier reads, so this panel still works against an engine without that change.
      var g = d.gps || null;
      var lat = g ? g.latitude : d.latitude;
      var lon = g ? g.longitude : d.longitude;
      if (typeof lat !== "number" || typeof lon !== "number") return;

      var fix = {
        lat: lat,
        lon: lon,
        accuracy: g && typeof g.accuracy_m === "number" ? g.accuracy_m : null,
        bearing: g && typeof g.bearing_deg === "number" ? g.bearing_deg : null,
        speed: g && typeof g.speed_mps === "number" ? g.speed_mps : null,
        source: g ? (g.fix_type || "unknown") : "unknown"
      };

      var moved = !state.lastFix
        || state.lastFix.lat !== fix.lat
        || state.lastFix.lon !== fix.lon;

      state.lastFix = fix;
      // Only restamp the age when the COORDINATES changed. The heartbeat republishes the last
      // known fix every ~2 s whether or not the phone produced a new one, so stamping on arrival
      // would make a frozen GNSS look permanently fresh — the precise lie this panel must not
      // tell. A first fix always stamps.
      if (moved || state.lastFixAt === null) state.lastFixAt = Date.now();

      placeFix(fix);
      renderFix(fix);
      renderAge();
      return;
    }

    if (msg.type === "governance_alert") {
      showAlert("Emergency", String(msg.action || "").replace(/_/g, " ").toLowerCase());
      return;
    }

    if (msg.type === "adl_alert" && msg.message) {
      showAlert("Alert", String(msg.message));
    }
  }

  function showAlert(title, detail) {
    el.alertTitle.textContent = title;
    el.alertDetail.textContent = detail || "";
    el.banner.hidden = false;
  }

  /* ------------------------------------------------------------- auth */

  function start(key) {
    state.key = key;
    el.gate.hidden = true;
    el.app.hidden = false;
    if (!state.map) initMap();
    // Leaflet measures its container on creation; the map is created while the gate is still
    // covering it in some flows, so tell it to re-measure now that it is actually visible.
    setTimeout(function () { state.map.invalidateSize(); }, 0);
    connect();
  }

  function signOut(reason) {
    try { localStorage.removeItem(KEY_STORAGE); } catch (e) { /* private mode */ }
    if (state.ws) {
      state.ws.onclose = null;
      state.ws.close();
      state.ws = null;
    }
    if (state.retryTimer) { clearTimeout(state.retryTimer); state.retryTimer = null; }
    state.key = null;
    el.app.hidden = true;
    el.gate.hidden = false;
    el.gateErr.hidden = !reason;
    if (reason) el.gateErr.textContent = reason;
  }

  el.gateForm.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var key = el.gateKey.value.trim();
    if (!key) return;
    try { localStorage.setItem(KEY_STORAGE, key); } catch (e) { /* private mode: session only */ }
    el.gateErr.hidden = true;
    start(key);
  });

  el.signout.addEventListener("click", function () { signOut(null); });
  el.follow.addEventListener("click", function () { setFollow(!state.follow); });
  el.center.addEventListener("click", function () {
    if (state.lastFix) state.map.setView([state.lastFix.lat, state.lastFix.lon], 17);
  });
  el.alertDismiss.addEventListener("click", function () { el.banner.hidden = true; });

  // The age ticks independently of the socket. That is the point: it keeps counting up when the
  // engine goes quiet, which is exactly when the operator needs to see it climbing.
  setInterval(function () {
    renderAge();
    if (state.lastMsgAt && Date.now() - state.lastMsgAt > 8000
        && state.ws && state.ws.readyState === WebSocket.OPEN) {
      setLink("dot-stale", "Connected — no data for 8 s");
    }
  }, 1000);

  var saved = null;
  try { saved = localStorage.getItem(KEY_STORAGE); } catch (e) { /* private mode */ }
  if (saved) start(saved); else el.gateKey.focus();
})();
