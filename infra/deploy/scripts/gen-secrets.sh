#!/usr/bin/env bash
# Create every secret file that is missing. Never overwrites an existing file, never prints a value.
#
# File modes: secrets/ is 700 (other users on this machine cannot enter it), files are 644.
# Containers run as non-root users (Postgres is uid 999) and bind-mounted files keep their host
# owner, so mode 600 would make them unreadable. The Docker daemon mounts the files directly, so
# the 700 directory does not get in its way. Production uses sops + age (P6), not this script.
set -euo pipefail

cd "$(dirname "$0")/../../.."
CADDY_IMAGE="${CADDY_IMAGE:-caddy:2}"

umask 022
mkdir -p secrets
chmod 700 secrets

# gen_hex NAME BYTES: random hex string, one line, no trailing newline.
gen_hex() {
  local file="secrets/$1"
  if [[ ! -s "$file" ]]; then
    openssl rand -hex "$2" | tr -d '\n' >"$file"
    chmod 644 "$file"
    echo "created $file"
  fi
}

gen_hex postgres_superuser 24
gen_hex dagster_db_password 24
gen_hex superset_db_password 24
gen_hex ingest_rw_password 24
gen_hex transform_rw_password 24
gen_hex bi_ro_password 24
gen_hex health_ro_password 24
gen_hex privacy_admin_password 24
# The pseudonymization key: 32 random bytes as hex. Losing it makes every respondent key unreproducible
# and changing it breaks linking over time, so it is created once and never overwritten; back it up.
gen_hex hmac_key_v1 32
gen_hex superset_admin_password 16
gen_hex superset_secret_key 32
gen_hex caddy_basic_auth_password 16

# Webhook signing secret in Standard Webhooks format: "whsec_" + base64 of 24 random bytes. The receiver
# verifies with it; the generator signs with it. Real Formbricks webhooks use the secret Formbricks made.
if [[ ! -s secrets/formbricks_main_webhook_secret ]]; then
  printf 'whsec_%s' "$(openssl rand -base64 24)" >secrets/formbricks_main_webhook_secret
  chmod 644 secrets/formbricks_main_webhook_secret
  echo "created secrets/formbricks_main_webhook_secret"
fi

# Credentials of pulled sources (LimeSurvey password, API keys): you add these files yourself.
mkdir -p secrets/sources

# Shared secret of the Google Forms Apps Script (the script property SHARED_SECRET).
if [[ ! -s secrets/google_forms_main_webhook_secret ]]; then
  openssl rand -hex 32 | tr -d '\n' >secrets/google_forms_main_webhook_secret
  chmod 644 secrets/google_forms_main_webhook_secret
  echo "created secrets/google_forms_main_webhook_secret"
fi

# Caddy wants a bcrypt hash, not the password. The hash is what Caddy reads; the readable password
# stays in secrets/caddy_basic_auth_password so you can log in to the Dagster UI.
if [[ ! -s secrets/caddy_basic_auth_hash ]]; then
  # Captured first, so a failed docker run leaves no empty file behind.
  hash="$(docker run --rm "$CADDY_IMAGE" caddy hash-password --plaintext "$(cat secrets/caddy_basic_auth_password)")"
  printf '%s' "$hash" >secrets/caddy_basic_auth_hash
  chmod 644 secrets/caddy_basic_auth_hash
  echo "created secrets/caddy_basic_auth_hash"
fi
