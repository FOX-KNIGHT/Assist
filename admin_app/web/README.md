# `admin_app/web/` — the web target's shell

Standard Flutter web scaffolding. **One Flutter codebase, two targets** — this directory is what
wraps the compiled Dart when the target is a browser.

```bash
flutter run -d chrome          # dev
flutter build web --release    # -> ../build/web
```

| File | What it is |
|---|---|
| `index.html` | The host page Flutter injects into |
| `manifest.json` | PWA manifest — name, icons, `display: standalone`, `orientation: portrait-primary` |
| `favicon.png` | |
| `icons/Icon-192.png`, `Icon-512.png`, and their `-maskable-` variants | PWA install icons |

---

## Why a web target exists at all

The caregiver should not be forced to sideload an APK to see where the person they are responsible
for is. `flutter run -d chrome` and `flutter build web` give the same app from the same source, and
every dependency was chosen to allow it:

- `web_socket_channel` has both a `dart:io` and a `dart:html` implementation, so the same call site
  compiles for each target.
- `http` likewise, for the guidance POST.
- `flutter_map` renders on both.
- `shared_preferences` stores the engine address and key on both.

That constraint is the reason this app is Flutter rather than two separate builds.

A **third**, zero-install surface exists as well:
[`../../Brand_New_Day-main/admin_panel/`](../../Brand_New_Day-main/admin_panel/README.md), plain
HTML + Leaflet served by the orchestrator at `http://<laptop-LAN-IP>:8000/admin`. Same data, same
honesty rules, no build step.

---

## Still unbranded

`manifest.json` carries Flutter's template defaults: `"name": "guardian_admin"`,
`"description": "A new Flutter project."`, and the Flutter blue `#0175C2` for both
`background_color` and `theme_color`. The icons are the stock Flutter icons.

The app itself is carefully designed — a Find My-derived dark visual language, described in
`../lib/README.md` — so the installed PWA currently looks nothing like the app inside it. Worth
fixing before anyone installs it to a home screen: set the display name, write a real description,
match `theme_color` to the app's true-black ground, and replace the six icons.

---

## Note on the 3D map

The web target uses the same MapLibre vector tiles as Android (OpenFreeMap Liberty, no API key, no
account, no billing). The **R8 problem is Android-only** — see `../android/README.md` — so a black
map on web is a different fault and should be diagnosed separately, not assumed to be the same
issue.
