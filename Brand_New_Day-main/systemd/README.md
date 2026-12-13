# `systemd/` — Linux service unit

One file: `blindassistant.service`.

```ini
[Unit]
Description=BlindAssistant Edge AI Wearable Core Stack
After=network.target docker.service
Requires=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/opt/BlindAssistant
ExecStart=/usr/bin/docker-compose up -d
ExecStop=/usr/bin/docker-compose down
```

## ⚠ This unit cannot currently work

It delegates entirely to `docker-compose`, and **`../docker-compose.yml` cannot build**: it declares
four services — `rust_governance`, `julia_physics`, `python_orchestrator`, `cpp_vision_core` — each
with `dockerfile: Dockerfile` in its own directory, and **there is not a single `Dockerfile`
anywhere in this repository**. The compose file also predates the dashboard (no `ui_dashboard`
service) and defaults `IPC_SECRET` to `blind_edge_secure`, which is not the `.env` value.

So this unit is a sketch of a deployment that has never been performed. Do not cite it, or the
compose file, as evidence the system containerises.

## The supported path

Windows, via `Boot-System.bat`. That is what is developed against, measured on, and verified.

## If you want this to work

1. Write the four Dockerfiles, or fewer — the master README argues in §5.10.6 that the process count
   should come down, and containerising six processes that already have a boot-order dependency
   between them multiplies the problem rather than solving it.
2. Add a `ui_dashboard` service, or serve the built dashboard as static files from FastAPI the way
   `admin_panel/` already is.
3. Pass `IPC_SECRET` and `DASHBOARD_API_KEY` from the host environment or a secrets file. Do **not**
   default them — the whole point of `SEC-01` / `SEC-05` is that the system refuses to start rather
   than run insecure.
4. Note that the GPU path needs `--gpus all` and the NVIDIA container toolkit, and that the phone
   link needs `adb` inside the container or on the host with the ports forwarded in.
5. Decide what `Type=oneshot` with `RemainAfterExit=yes` should become — as written, systemd has no
   idea whether the stack is actually healthy after `ExecStart` returns, which defeats the point of
   supervising it.

Until then, either delete this file and `docker-compose.yml`, or write the Dockerfiles. Leaving a
plausible-looking deployment path that has never run is the same failure mode this repo's honesty
pattern exists to prevent everywhere else.
