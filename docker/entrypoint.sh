#!/bin/bash
# Prepares the sandbox as root, then starts its daemon without the rights that this took.
set -euo pipefail

say() { echo "flow-sandbox: $*" >&2; }

# -- folders -------------------------------------------------------------------------------

# Programs in here can write to these volumes, so a path may have become a link to elsewhere.
folder() { # owner group mode path
  if [[ -L $4 ]]; then rm -- "$4"; fi
  install -d -o "$1" -g "$2" -m "$3" -- "$4"
}
folder browser browser   0700 /data/profile
folder root    workspace 2775 /private/workspace  # only the group workspace gets into /private
folder root    workspace 2775 /private/workspace/downloads
folder root    visitors  2775 /without-logins
folder root    visitors  2775 /without-logins/downloads
folder root    root      0711 /data/browsers      # one folder each, made by the daemon
rm -rf -- /run/flow/control/*                     # sockets that nobody answers any more
folder root    flow      0711 /run/flow/control   # passing through is all that anyone needs
folder root    flow      0711 /run/flow/control/vnc
folder root    root      0755 /run/flow/policies
folder root    root      1777 /tmp/.X11-unix
folder root    root      0711 /people             # one folder each, see people.py
folder root    root      0755 /chrome             # regular Chrome, see chrome.py

source /usr/local/lib/flow/firewall.sh

# -- daemon --------------------------------------------------------------------------------

# Nothing after this point can change the firewall again.
exec setpriv --bounding-set=-net_admin,-setpcap --inh-caps=-all \
  python -Im flow.sandbox.daemon
