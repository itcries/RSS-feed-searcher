#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu/Debian server for ContentFetch. Run as root:
#   curl -fsSL https://raw.githubusercontent.com/itcries/RSS-feed-searcher/main/deploy/server-setup.sh | bash
# It installs Docker, downloads the app to /opt/contentfetch, asks for the address and a
# password, starts everything and prints what to add to GitHub for automatic updates.
set -euo pipefail
REPO="${REPO:-https://github.com/itcries/RSS-feed-searcher.git}"
DIR=/opt/contentfetch
exec </dev/tty   # read answers from the keyboard even when piped from curl

echo "== 1/5 Docker"
if ! command -v docker >/dev/null; then curl -fsSL https://get.docker.com | sh; fi
apt-get install -y git >/dev/null 2>&1 || true

echo "== 2/5 App code -> $DIR"
if [[ -d $DIR/.git ]]; then git -C "$DIR" pull --ff-only; else git clone "$REPO" "$DIR"; fi
cd "$DIR"
if [[ ! -f searxng/settings.yml ]]; then
  sed "s/__SECRET__/$(openssl rand -hex 32)/" searxng/settings.yml.template > searxng/settings.yml
fi

echo "== 3/5 Address and password"
ip=$(curl -fsS https://api.ipify.org || hostname -I | awk '{print $1}')
read -rp "Domain for the app (e.g. app.moyepravo.com.ua; empty = use http://$ip): " domain
read -rp "Login name [admin]: " user; user=${user:-admin}
while true; do
  read -rsp "Password: " pass; echo
  read -rsp "Repeat password: " pass2; echo
  [[ -n $pass && $pass == "$pass2" ]] && break
  echo "Passwords differ or empty, try again."
done
hash=$(docker run --rm caddy:2 caddy hash-password --plaintext "$pass")
{
  echo "SITE_ADDRESS=${domain:-:80}"
  echo "APP_USER=$user"
  echo "APP_PASSWORD_HASH=$hash"
} > deploy/server.env
chmod 600 deploy/server.env

echo "== 4/5 Starting (first build takes ~5-10 minutes)"
docker compose -f docker-compose.prod.yml up -d --build

echo "== 5/5 Key for automatic updates from GitHub"
key=/root/.ssh/contentfetch_deploy
mkdir -p /root/.ssh && chmod 700 /root/.ssh
[[ -f $key ]] || ssh-keygen -q -t ed25519 -N "" -C "github-actions-deploy" -f "$key"
grep -qf "$key.pub" /root/.ssh/authorized_keys 2>/dev/null || cat "$key.pub" >> /root/.ssh/authorized_keys
chmod 600 /root/.ssh/authorized_keys

cat <<MSG

Done. Open: ${domain:+https://$domain}${domain:-http://$ip}   (login: $user)
Add your Claude API key on the Settings page there.

For automatic updates, on GitHub open the repository -> Settings -> Secrets and variables ->
Actions -> New repository secret, and add three secrets:
  DEPLOY_HOST     $ip
  DEPLOY_USER     root
  DEPLOY_SSH_KEY  (everything between the lines below, including BEGIN/END)
----------------------------------------------------------------
$(cat "$key")
----------------------------------------------------------------
MSG
