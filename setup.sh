#!/bin/sh
# Creates .env with random secrets. Usage: ./setup.sh <name-or-IP-of-this-server> [port]
set -eu
cd "$(dirname "$0")"
if [ -e .env ]; then echo ".env already exists, so nothing was changed."; exit 0; fi
host="${1:-}"; port="${2:-8443}"
if [ -z "$host" ]; then echo "Usage: ./setup.sh <name-or-IP-of-this-server> [port]"; exit 1; fi
case "$host" in *[!A-Za-z0-9.-]*) echo "That does not look like a name or an IP address."; exit 1;; esac
case "$port" in ''|*[!0-9]*) echo "The port must be a number."; exit 1;; esac
rand() { od -An -tx1 -N"$1" /dev/urandom | tr -d " \n"; }
code="$(rand 6)"
umask 077
sed -e "s|^SITE_HOST=.*|SITE_HOST=$host|" -e "s|^APP_PORT=.*|APP_PORT=$port|" -e "s|^SITE_URL=.*|SITE_URL=https://$host:$port|" \
    -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(rand 24)|" -e "s|^APP_SECRET=.*|APP_SECRET=$(rand 32)|" \
    -e "s|^SETUP_CODE=.*|SETUP_CODE=$code|" .env.example > .env
echo "Created .env. Next: docker compose up -d --build"
echo "Then open https://$host:$port and enter this setup code: $code"
