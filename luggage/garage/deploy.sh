#!/bin/bash
# Run from hex: copies the config to Luggage, writes .env from 1Password, and (re)starts Garage.
set -euo pipefail
cd "$(dirname "$0")"
unset OP_SERVICE_ACCOUNT_TOKEN
dir=/volume1/docker/garage
ssh luggage "sudo -n mkdir -p $dir /volume1/garage/meta /volume1/garage/data"
# Synology SFTP is chrooted, so scp cannot reach /tmp.
for f in compose.yaml garage.toml; do ssh luggage "cat > /tmp/garage-$f" < "$f"; done
op --account thegreens.1password.com inject -i env.tpl | ssh luggage "umask 077; cat > /tmp/garage.env"
ssh luggage "sudo -n install -m 644 /tmp/garage-compose.yaml $dir/compose.yaml && sudo -n install -m 644 /tmp/garage-garage.toml $dir/garage.toml && sudo -n install -m 600 /tmp/garage.env $dir/.env && rm -f /tmp/garage-compose.yaml /tmp/garage-garage.toml /tmp/garage.env && cd $dir && sudo -n /usr/local/bin/docker compose up -d"
