#!/bin/sh
set -eu
user=${1:?the job user}
root=${2:?the clones folder}
package=${3:-}
if [ "$user" = root ]; then
    echo "job-distro-setup: the job user is not root" >&2
    exit 2
fi
if command -v apt-get >/dev/null 2>&1; then
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends git python3 procps ca-certificates nodejs npm
else
    echo "job-distro-setup: no apt-get here: install git, python3, procps and node with npm by hand, then run this again" >&2
    exit 1
fi
if [ -n "$package" ]; then
    npm install -g "$package"
fi
if ! id "$user" >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash "$user"
fi
passwd -l "$user" >/dev/null
for group in sudo wheel admin; do
    if getent group "$group" >/dev/null 2>&1; then
        gpasswd -d "$user" "$group" >/dev/null 2>&1 || true
    fi
done
rm -f "/etc/sudoers.d/$user"
mkdir -p "$root"
chown "$user:$user" "$root"
printf '[automount]\nenabled=false\n[interop]\nenabled=false\n[user]\ndefault=%s\n' "$user" > /etc/wsl.conf
echo "job-distro-setup: done; stop the distro (wsl --terminate) so /etc/wsl.conf takes effect"
