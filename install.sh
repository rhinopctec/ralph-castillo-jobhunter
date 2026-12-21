#!/usr/bin/env bash
# JobHunter quick installer for a Linux Docker host. Safe to run again: it backs up,
# updates the install, and never changes the secrets in an existing .env.
#
#   curl -fsSL https://raw.githubusercontent.com/rhinopctec/ralph-castillo-jobhunter/main/install.sh | bash
#
# Optional settings:
#   JOBHUNTER_DIR    install folder (default: ~/docker/jobhunter)
#   JOBHUNTER_HOST   name or IP address you will type in the browser (default: this server's IP)
#   JOBHUNTER_PORT   port to browse to (default: 8443)
#   e.g.  curl -fsSL <url> | JOBHUNTER_PORT=9443 bash
set -euo pipefail

REPO_URL="https://github.com/rhinopctec/ralph-castillo-jobhunter.git"
export GIT_TERMINAL_PROMPT=0   # fail instead of asking for a login if the repo is private

say()  { printf '\n==> %s\n' "$*"; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

# Print the value of a setting in .env (empty if it is not set)
env_value() { sed -n "s/^$1=//p" .env | tail -n 1 | tr -d '\r'; }
set_env()   { sed -i "s|^$1=.*|$1=$2|" .env; }

main() {
  local dir="${JOBHUNTER_DIR:-$HOME/docker/jobhunter}" host="${JOBHUNTER_HOST:-}" port="${JOBHUNTER_PORT:-}"
  local running="" owner="" id="" self="" backup=""

  # --- Checks -------------------------------------------------------------
  [ "$(uname -s)" = "Linux" ] || die "Run this on your Linux Docker host."
  command -v docker >/dev/null || die "Docker is not installed. Install it, then run this again:
  curl -fsSL https://get.docker.com | sh"
  docker info >/dev/null 2>&1 || die "Can't reach Docker. Run this as root (sudo -i), and check that Docker is running."
  docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing. Install the docker-compose-plugin package."
  if [ -n "$port" ]; then
    [[ "$port" =~ ^[1-9][0-9]{0,4}$ ]] && [ "$port" -le 65535 ] || die "JOBHUNTER_PORT must be a number from 1 to 65535."
  fi
  if [ -n "$host" ]; then
    [[ "$host" =~ ^[A-Za-z0-9.-]+$ ]] || die "JOBHUNTER_HOST must be a name or an IPv4 address, without https:// or a port."
  fi

  # Run from inside a copy of the project: install that copy
  self="${BASH_SOURCE[0]:-}"
  if [ -z "${JOBHUNTER_DIR:-}" ] && [ -f "$self" ]; then
    self="$(cd "$(dirname "$self")" && pwd -P)"
    if [ -f "$self/docker-compose.yml" ] && [ -f "$self/app/main.py" ]; then dir="$self"; else self=""; fi
  else
    self=""
  fi
  dir="$(realpath -m "$dir")"

  # Two installs on one server would share an image and compete for the port
  for id in $(docker ps -aq --filter label=com.docker.compose.service=web); do
    [ "$(docker inspect -f '{{.Config.Image}}' "$id")" = "jobhunter:local" ] || continue
    owner="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$id")"
    [ "$owner" = "$dir" ] || die "JobHunter is already installed from: ${owner:-an unknown folder}
To update it, run this again with JOBHUNTER_DIR set to that folder."
    running="$(docker inspect -f '{{.State.Running}}' "$id")"
  done

  # --- Back up, then get the code -------------------------------------------
  if [ "$running" = "true" ]; then
    say "Backing up the database"
    backup="$dir/backups/jobhunter-$(date +%Y%m%d-%H%M%S).sql.gz"
    (
      umask 077
      mkdir -p "$dir/backups"
      cd "$dir"
      docker compose exec -T db pg_dump -U jobhunter jobhunter </dev/null | gzip > "$backup.part"
    ) || die "Backup failed, so nothing was changed."
    mv "$backup.part" "$backup"
    echo "Saved $backup"
  fi

  if [ -n "$self" ]; then
    say "Using the copy in $dir"
  elif [ -d "$dir/.git" ]; then
    command -v git >/dev/null || die "git is not installed. On Debian or Ubuntu: apt update && apt install -y git"
    say "Updating $dir"
    git -C "$dir" pull --ff-only || die "Could not update $dir, so the app was left as it was.
If the message above mentions a username, the GitHub repository is private.
Otherwise check for local changes with: git -C $dir status"
  elif [ -d "$dir" ] && [ -n "$(ls -A "$dir")" ]; then
    die "$dir already has files in it and is not a git copy. Set JOBHUNTER_DIR to another folder."
  else
    command -v git >/dev/null || die "git is not installed. On Debian or Ubuntu: apt update && apt install -y git"
    say "Downloading JobHunter to $dir"
    mkdir -p "$(dirname "$dir")"
    git clone --depth 1 "$REPO_URL" "$dir" || die "Could not download JobHunter. The GitHub repository must be public for this to work."
  fi
  cd "$dir"

  # --- Settings -------------------------------------------------------------
  if [ ! -f .env ]; then
    # New secrets cannot open a database made with the old ones
    if [ -n "$(docker volume ls -q --filter label=com.docker.compose.project=jobhunter --filter label=com.docker.compose.volume=postgres_data)" ]; then
      die "Found existing JobHunter data, but no .env file in $dir.
Put your original .env back in that folder, then run this again."
    fi
    [ -n "$host" ] || host="$(hostname -I 2>/dev/null | awk '{print $1}')" || true
    [ -n "$host" ] || die "Could not find this server's IP address. Run this again with JOBHUNTER_HOST set to it."
    say "Creating .env with new secrets"
    sh setup.sh "$host" "${port:-8443}" >/dev/null
  else
    say "Keeping your existing .env"
    if [ -n "$host$port" ]; then
      host="${host:-$(env_value SITE_HOST)}"; port="${port:-$(env_value APP_PORT)}"
      set_env SITE_HOST "$host"; set_env APP_PORT "$port"; set_env SITE_URL "https://$host:$port"
    fi
  fi
  chmod 600 .env
  port="$(env_value APP_PORT)"; port="${port:-8443}"

  if [ "$running" != "true" ] && command -v ss >/dev/null && [ -n "$(ss -Hltn "sport = :$port")" ]; then
    die "Port $port is already in use. Run this again with another one, e.g. JOBHUNTER_PORT=9443"
  fi

  # --- Start ----------------------------------------------------------------
  say "Building and starting JobHunter (the first build takes a few minutes)"
  if ! docker compose up -d --build --wait --wait-timeout 300 </dev/null; then
    docker compose logs --tail 50 </dev/null || true
    die "JobHunter did not start properly. The log above should show why."
  fi
  # An updated Caddyfile is only picked up by a restart
  [ "$running" != "true" ] || docker compose restart caddy </dev/null

  say "JobHunter is running: $(env_value SITE_URL)"
  # Remind until the account exists, even if an earlier run stopped partway
  if docker compose exec -T web python -c "import sys
from app.db import SessionLocal
from app.models import User
with SessionLocal() as db: sys.exit(db.get(User, 1) is not None)" </dev/null >/dev/null 2>&1; then
    cat <<MSG

Next:
  1. Open that address. The browser warns about the certificate the first time,
     because the app makes its own.
  2. Create your account with this setup code: $(env_value SETUP_CODE)
  3. Keep a copy of $dir/.env in your password manager.
MSG
  fi
}

# Everything is in main() so a partly downloaded script does nothing
main "$@"
