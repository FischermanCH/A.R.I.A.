# Publish runbook: Alpha1184 (release candidate)

This runbook is not authorization to publish. Execute it only after a separate explicit release grant from the owner (`FREIGABE: CODE` and `FREIGABE: BUILD` do not cover it).

## Preconditions (public gate tier, AGENTS section 8)

- Reviewed image digest equals the exported TAR (`<tar-path>`, alias byte-identical).
- Full pytest once; `import aria.main`; `tests/e2e/test_basics_smoke.py` all nine Vibe:Lab combinations individually; edit-page e2e; `webkit_journal.py`.
- `scripts/e2e/fresh_install.sh <image>` green.
- Upgrade from every public baseline: `scripts/e2e/upgrade_604.sh <image>` (default source 604) and the same with `ARIA_E2E_UPGRADE_SOURCE_IMAGE=fischermanch/aria:0.1.0-alpha.1007`. If the `seed604` stage does not apply to the 1007 image this is a harness gap to report, not to skip.
- Theme pass and visual baseline; `scripts/release/capture_public_screenshots.py`.
- `scripts/release/check_public_candidate.py` (private hosts, home paths, secret patterns, OCR) passes.
- Owner has run the candidate on the installed system for a few days and the open-defect list is empty.

## Public metadata (only in this step)

- Owner switches `## 0.1.0-alpha1184 ... [intern]` to `[public]` in `CHANGELOG.de.md` and the identical heading in `CHANGELOG.md`.
- Gate evidence for 1184: PENDING. The 1110 gates (all green on 2026-11-12) do not carry over to the 1184 image; paste the 1184 results here after the BUILD run.
- README (EN and DE), exact edits for this step: `## Public release status` -> `Current published release: `0.1.0-alpha1184`` and the matching German sentence `Aktuell veröffentlicht ist `0.1.0-alpha1184`` (replace the `Internal builds after Alpha1007` sentence by a note that further internal builds stay unpublished until a separate release step). Do this only in the release step, not earlier, because it states what is already public. Also refresh any highlights section from the GitHub release notes. Screenshots stay out; the website link stays at the top.
- `docs/release/docker-hub-overview.md`: release-candidate section and image tags -> 1184; paste the file into the Docker Hub overview page by hand (docker push does not update it).
- Finalise `github-release-v0.1.0-alpha.1184.md` and `alpha1184-upgrade-note.md` (drop the DRAFT banner).

## Git staging (never `git add --all`)

The product tree has been uncommitted since the Alpha1007 tag: modified tracked files, plus untracked new files such as `aria/modules/vibelab/`, `aria/static/shell.css`, `shell.js`, `vibelab.js`, `vibelab.css`, new templates and tests (including the vendored terminal library `aria/static/vendor/xterm/`, which must be staged; `git add aria` covers it, so check it in `git diff --cached --name-only`).

```bash
git status --short                       # read the WHOLE list
git add aria tests scripts docs pyproject.toml README.md CHANGELOG.md CHANGELOG.de.md AGENTS.md
git status --short | grep -v '^[AMD] '   # nothing unexpected may remain untracked
git diff --cached --name-only | grep -E '(^|/)(\.codex|\.claude|data|config/secrets|\.env)' && echo STOP
python3 scripts/release/check_public_candidate.py --require-private-patterns --ocr
python3 scripts/release/check_public_candidate.py
```

Stage `AGENTS.md` only if the owner confirms it ships; `_iphone_check/`, `.codex/`, `.claude/`, `data/`, `test-results/` and `*.tar` stay out (see `.gitignore`).

## Git and GitHub

```bash
git commit -m 'Release alpha1184'
git tag -a v0.1.0-alpha.1184 -m 'ARIA 0.1.0-alpha1184'
git push origin main
git push origin v0.1.0-alpha.1184
gh release create v0.1.0-alpha.1184 --title 'ARIA 0.1.0-alpha1184' --notes-file docs/release/github-release-v0.1.0-alpha.1184.md --prerelease
```

Never force-push or move an existing release tag.

## Docker Hub

Push the reviewed image without rebuilding:

```bash
docker push fischermanch/aria:0.1.0-alpha.1184
docker tag fischermanch/aria:0.1.0-alpha.1184 fischermanch/aria:alpha
docker tag fischermanch/aria:0.1.0-alpha.1184 fischermanch/aria:latest
docker push fischermanch/aria:alpha
docker push fischermanch/aria:latest
```

Verify that all three remote tags resolve to the same digest, the GitHub release is visible, then run the website sync (`scripts/release/website_sync.sh`) and update the Docker Hub overview page.
