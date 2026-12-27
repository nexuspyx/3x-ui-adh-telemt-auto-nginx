#!/bin/bash
set -eu
cd "$(dirname "$0")"
case "$(uname -m)" in
    x86_64) arch=amd64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) echo "Архитектура не поддерживается"; exit 1 ;;
esac
tag=interests-v1.0.0
base="https://github.com/nexuspyx/3x-ui-adh-telemt-auto-nginx/releases/download/$tag"
binary="sm-interests-linux-$arch"
if [[ ! -f "$binary" ]]; then
    curl -q -fsSL --proto '=https' --proto-redir '=https' --max-time 120 "$base/$binary" -o "$binary"
    curl -q -fsSL --proto '=https' --proto-redir '=https' --max-time 30 "$base/SHA256SUMS" -o SHA256SUMS
fi
grep -E "^[a-f0-9]{64}  $binary$" SHA256SUMS | sha256sum --check --strict -
if ! id sm-interests >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --shell /usr/sbin/nologin sm-interests
fi
install -d -m 0755 /var/lib/sm-interests-root /etc/sm-interests
if [[ ! -e /etc/sm-interests/interests-catalog.json ]]; then
    install -m 0644 interests-catalog.json /etc/sm-interests/
fi
install -m 0644 interests.html interests_api.py interests_ids.py /usr/local/bin/
install -m 0755 "$binary" /usr/local/bin/sm-interests
install -d -o sm-interests -g sm-interests -m 0700 /var/lib/server-manager/interests
for unit in sm-interests-ids.service sm-interests-ids.timer sm-interests.service sm-interests-expire.service sm-interests-expire.timer; do
    install -m 0644 "$unit" /etc/systemd/system/
done
systemctl daemon-reload
systemctl enable --now sm-interests-expire.timer
if systemctl is-active --quiet sm-interests.service; then
    systemctl restart sm-interests.service
fi
