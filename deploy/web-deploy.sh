#!/bin/bash
# Lovable-Oberfläche aus GitHub bauen und als Container ryh-ccmail/web:local bereitstellen (wie web-deploy.sh im CC).
# Baut auf dem Server mit vite.static.config.ts (Mock dort fest aus), bun-Version fest.
#   bash /opt/ryh-ccmail/repo/deploy/web-deploy.sh
set -euo pipefail
W=/opt/ryh-ccmail/web
[ -d "$W/.git" ] || git clone -q gh-ccm-web:RyhGroup/pixel-perfect-screenshot.git "$W"
git -C "$W" pull -q --ff-only
echo "Web-Stand: $(git -C "$W" log -1 --format='%h %s')"
# Lovable nutzt bun (bun.lock); fester Stand, keine Änderung des Lockfiles
docker run --rm -v "$W":/src -w /src -e VITE_CCM_MOCK= oven/bun:1.3.5-alpine sh -c "bun install --frozen-lockfile && bun run build"
grep -rqs "MOCK DATA" "$W/dist" && echo "WARNUNG: Mock-Hinweis im Build gefunden"
cat > "$W/Dockerfile.ccm" <<'DF'
FROM caddy:2.10.2-alpine
COPY dist /srv
RUN printf ':80 {\n  root * /srv\n  encode zstd gzip\n  try_files {path} /index.html\n  file_server\n  @assets path /assets/*\n  header @assets Cache-Control "public, max-age=31536000, immutable"\n  header /index.html Cache-Control "no-store"\n}\n' > /etc/caddy/Caddyfile
DF
docker build -q -f "$W/Dockerfile.ccm" -t ryh-ccmail/web:local "$W"
docker compose -p ryh-ccmail --env-file /opt/ryh-ccmail/.env -f /opt/ryh-ccmail/repo/deploy/compose.yml --profile web up -d web caddy
