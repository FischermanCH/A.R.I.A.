# Releases and Upgrades

Current public alpha: `0.1.0-alpha1007`. If you are coming from `0.1.0-alpha604`, create a backup under `/config/backup` and read the upgrade notes in `CHANGELOG.md` before switching the image.

ARIA has three update stories. Keep them separate.

## 1. Managed installs created with `aria-setup`

This is the preferred public path.

Typical commands:

```bash
cd /opt/aria/aria
./aria-stack.sh update
./aria-stack.sh health
./aria-stack.sh logs
```

Normal `aria-stack.sh update` recreates only `aria`. Qdrant and all volumes remain untouched.
After ARIA is healthy again, managed/internal helpers remove dangling Docker image layers and unused old ARIA Docker images. They do not prune containers, volumes, sidecars, or tagged non-ARIA images.

ARIA can show a third-party sidecar inventory on `/stats` in the "Runtime & services" check block when Docker container metadata is available to the runtime. If the runtime cannot see Docker, that is informational; normal updates still leave sidecars unchanged.

If a release changes the stack layout itself, use:

```bash
aria-setup upgrade --install-dir /opt/aria/aria
```

Use `update-all` or `repair` only when release notes or recovery guidance explicitly say so.

After a deliberate sidecar/full-stack update, verify:

1. `/health` and the "Runtime & services" check block on `/stats`
2. `Memory / Qdrant` plus one memory-backed chat or notes lookup
3. provider/web-tooling readiness if web answers are enabled
4. `/updates`, so the controlled update path is still reachable

The page `/updates` (menu Help → Updates) shows the installed version, the latest public version and the release notes on every installation. On managed installs with an active `aria-updater` helper, an admin can start the controlled update there with "Start update"; the helper status, the current step and the "Update log" appear on the same page, and the page reconnects automatically after the restart. An admin can alternatively ask for the update in chat; it is confirmed before it starts. Free-form Docker or Portainer setups stay manual.

## 2. Manual public Docker Compose installs

Normal update:

```bash
docker compose -f docker-compose.public.yml pull aria
docker compose -f docker-compose.public.yml up -d --no-deps --force-recreate aria
```

Rules:

- keep the same compose file
- keep the same compose project name
- keep the same volumes
- use host-side Docker commands unless the stack deliberately includes the managed helper

## 3. Internal local TAR builds

This path is for internal alpha testing:

- `aria-pull`
- `docker/update-local-aria.sh`
- `docker/portainer-stack.alpha3.local.yml`
- local image `aria:alpha-local`

## Host-side upgrade helper

`docker/aria-host-update.sh` can detect and update Compose-based ARIA stacks.

Main commands:

- `docker/aria-host-update.sh detect`
- `docker/aria-host-update.sh update --project <name> --dry-run`
- `docker/aria-host-update.sh update --project <name>`
- `docker/aria-host-update.sh update --project <name> --target-image fischermanch/aria:<version>`

Safety behavior:

- recreates the selected `aria` service only
- leaves Qdrant and all volumes untouched
- refreshes managed helper files from the target image before recreating ARIA
- preflights the intended host port before recreating ARIA
- prunes dangling layers and unused old ARIA images only after a successful health check
- aborts safely if another process or container owns that port

## Quick checks

- `aria --version`
- `aria version-check`
- `/stats` startup check ("Startup checks" block)
- `/updates` helper status on managed installs
- browser hard reload after large UI/CSS updates

References:

- [`CHANGELOG.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/CHANGELOG.md)
- [`docs/release/versioning.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/docs/release/versioning.md)
- [`docs/setup/setup-overview.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/docs/setup/setup-overview.md)
