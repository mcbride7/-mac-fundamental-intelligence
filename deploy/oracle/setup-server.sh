#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu server: Docker, firewall ports 80/443, swap, daily backups.
# Run from the repo:  bash deploy/oracle/setup-server.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "== Installing Docker"
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
fi

echo "== Opening ports 80 and 443 in the server's own firewall (Oracle images block them)"
for p in 80 443; do
  sudo iptables -C INPUT -p tcp --dport $p -m state --state NEW -j ACCEPT 2>/dev/null ||
    sudo iptables -I INPUT 6 -p tcp --dport $p -m state --state NEW -j ACCEPT
done
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y iptables-persistent >/dev/null
sudo netfilter-persistent save

echo "== Adding 4 GB of swap (headroom for building the website)"
if ! sudo swapon --show | grep -q /swapfile; then
  sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

echo "== Daily database backup at 02:30 (keeps 14 days, in ~/mfi-backups)"
chmod +x "$HERE/backup.sh" "$HERE/update.sh"
( crontab -l 2>/dev/null | grep -v mfi-backup; echo "30 2 * * * $HERE/backup.sh >> $HOME/mfi-backups/backup.log 2>&1 # mfi-backup" ) | crontab -
mkdir -p "$HOME/mfi-backups"

echo "Done. Log out and back in (so Docker works without sudo), then follow Step 5 of the guide."
