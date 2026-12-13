# `admin_panel/` — the caregiver web panel

**Guardian.** Live location for an assisted user, opened in any browser at
`http://<laptop-LAN-IP>:8000/admin`. Served as static files by the orchestrator's FastAPI app; there
is no build step, no bundler, no framework and no `node_modules`.

```
index.html    4.4 KB   the gate, the alert banner, the map, the metrics panel
app.js       14.0 KB   the whole client: WebSocket, map, fix ageing, alerts
styles.css    9.1 KB   dark-first, safe-area aware, no framework
```

It is the zero-install counterpart to [`../../admin_app/`](../../admin_app/), the Flutter app. Same
data, same rules, one is a URL and the other is an APK.

---

## What it shows

- The assisted person's position on a Leaflet map, with the **accuracy circle the phone actually
  reported**.
- **Fix age**, as the lead metric.
- Accuracy, speed, bearing, coordinates, source, motion state, battery.
- A breadcrumb trail, capped at **240 points** — enough to read where someone has been walking,
  short enough that a long session does not turn the map into a scribble.
- A **follow** toggle and a **centre** button.
- An emergency banner above the map when the governance tier dispatches one.

Leaflet is pinned with **Subresource Integrity** (`leaflet@1.9.4`, SHA-256), because this panel is
opened on a phone over the LAN and a silently swapped map library is not something the operator
could notice.

---

## The two ideas that drive the whole file

**1. A position is meaningless without its age.** The engine's heartbeat is ~2 s and the phone's
GNSS is slower, so a fix can go stale while the WebSocket stays perfectly healthy. "Connected" and
"current" are therefore tracked and displayed as **separate things**. A dot that keeps rendering
confidently from a 40-second-old fix is the exact failure mode this panel exists to prevent.

```
AGE_STALE_S = 10     // at walking pace, ~14 m of uncertainty on top of reported accuracy
AGE_DEAD_S  = 30     // past this the marker is dimmed — it is history, not a location
```

The age ticks on its own timer (`setInterval`), so it keeps climbing when the engine goes quiet —
which is exactly when a caregiver needs to see it climbing.

**2. Never draw precision the fix does not have.** A phone GNSS fix is 3–5 m at best and much worse
indoors — an indoor recording used in development reported **100 m**. The accuracy circle is drawn
whenever the phone reported a radius, and its **absence is stated rather than hidden**. Fields the
phone did not report render as `—`, never as `0`.

---

## Read-only, by design

The panel has **no command surface**. It consumes the orchestrator's existing `/ws/telemetry`
socket and adds no new backend surface beyond ADMIN-01, which widened the GPS object already being
broadcast.

A guardian session left open on an unlocked phone cannot steer the person it is watching. That is
not a limitation to be fixed later; it is the design.

---

## Auth

The gate takes the engine's `DASHBOARD_API_KEY` and stores it in `localStorage` under
`guardian.dashboard_key`. It is sent only to that engine. `signOut()` clears it.

The WebSocket carries the key as a query token; `main.py` closes the connection with
`WS_1008_POLICY_VIOLATION` without a matching one.

---

## Structure of `app.js`

One IIFE, `"use strict"`, no dependencies beyond Leaflet.

| Function | Role |
|---|---|
| `initMap`, `setFollow` | Leaflet setup. `dragstart` releases follow — a user gesture, not our own programmatic camera move |
| `placeFix` | Marker, accuracy circle, trail append |
| `renderAge`, `renderFix` | The metric panel; `fmtAge`, `compass` format |
| `connect`, `scheduleRetry`, `messageUrl` | WebSocket lifecycle with backoff |
| `handle` | Message dispatch |
| `showAlert` | The emergency banner |
| `start`, `signOut` | Gate transitions |
| `setLink` | The three-state link indicator |

---

## Mobile

`viewport-fit=cover` plus safe-area insets in `styles.css` keep the controls clear of the notch and
the home indicator when the panel is opened full-screen on a phone. `color-scheme: dark light`.

---

## Upgrade notes

- **This is LAN-only, with a shared bearer token.** For anything beyond a demo it needs a relay
  server with TLS, per-device credentials and revocation. That is a different architecture, not a
  settings change — say so rather than letting the limitation read as temporary.
- **Add the aerial spatial view.** `/api/spatial` and `spatial_state.py` already publish per-object
  `depth_m` / `lateral_m` in the user's own frame, with an honest `measured` / `assumed` /
  `relative` flag. The Flutter app renders it (`admin_app/lib/spatial.dart`); this panel does not.
  It is the more operationally useful view of the two — the map answers "where in the city is she",
  the aerial view answers "what is around her right now".
- **Consider vector tiles** if 3D buildings matter here as they do in the Flutter app. Leaflet with
  raster tiles cannot extrude; MapLibre GL JS with the same OpenFreeMap Liberty style the Flutter
  app uses would give parity with no API key and no billing.
- **Keep the honesty rules identical between this panel and the Flutter app.** They render the same
  data for the same person, and a discrepancy between them is worse than either being wrong alone.
