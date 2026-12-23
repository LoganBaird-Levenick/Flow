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
folder root    flow      0711 /run/flow/control   # passing through is all that anyone needs
folder root    flow      0711 /run/flow/control/vnc
folder root    root      0755 /run/flow/policies
folder root    root      1777 /tmp/.X11-unix
folder root    root      0711 /people             # one folder each, see people.py

# -- firewall ------------------------------------------------------------------------------

# The sandbox may talk to the internet but not to this machine or its network: a web page
# must not be able to steer the agent to a router, a NAS or a cloud metadata service.
: "${FLOW_ALLOW_LAN:=}"
repl_network=${FLOW_REPL_NETWORK:-on}
if [[ -n ${FLOW_ALLOWED_DOMAINS:-} ]]; then repl_network=off; fi

# Browser n belongs to the users browser<n> and agent<n>, or browser and agent for the first
# one. It listens on port 9222 + n. See desktop.py. The REPL of a task that may open certain
# sites only runs as offline<n> instead, and never gets to the network. From 16 on, these are the
# main browsers of other people.
agents="1002, 1301-1322"
offline="1401-1422, 1500" # 1500: the viewer, which reads files and prints pages
own_browser_only() {
  local n user
  for n in {0..22}; do
    user=$((n == 0 ? 1002 : 1300 + n))
    [[ $n == 0 ]] || user+=", $((1400 + n))"
    echo "oifname lo tcp dport $((9222 + n)) meta skuid { root, $user } accept"
  done
  echo "oifname lo tcp dport 9222-9244 reject with tcp reset"
}

family() { if [[ $1 == *:* ]]; then echo ip6; else echo ip; fi; }

ruleset() {
  local allowed="" blocked="" entry key
  if [[ $FLOW_ALLOW_LAN != all ]]; then
    blocked=$'ip daddr @private4 reject\nip6 daddr @private6 reject'
    for entry in ${FLOW_ALLOW_LAN//,/ }; do
      allowed+="$(family "$entry") daddr $entry accept"$'\n'
    done
    # Without a user-defined network, Docker passes on the host's own name servers.
    while read -r key entry _; do
      if [[ $key == nameserver && $entry != 127.* && $entry != ::1 ]]; then
        allowed+="$(family "$entry") daddr ${entry%%\%*} meta l4proto { tcp, udp } th dport 53 accept"$'\n'
      fi
    done < /etc/resolv.conf
  fi

  cat <<RULES
table inet flow_guard {
  set private4 {
    type ipv4_addr; flags interval
    elements = { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12,
                 192.0.0.0/24, 192.168.0.0/16, 198.18.0.0/15, 224.0.0.0/4, 240.0.0.0/4 }
  }
  set private6 {
    type ipv6_addr; flags interval
    elements = { fc00::/7, fe80::/10, ff00::/8 }
  }
  chain output {
    type filter hook output priority filter; policy accept;
$(own_browser_only)
$(if [[ $repl_network == off ]]; then offline+=", $agents"; fi
    # Loopback stays open for the connection to Chrome. 127.0.0.11 is Docker's name server.
    echo "meta skuid { $offline } ip daddr != 127.0.0.1 reject"
    echo "meta skuid { $offline } ip6 daddr != ::1 reject")
    oifname "lo" accept
    ct state established,related accept
    icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert, nd-router-solicit } accept
    # Docker's name server asks the real ones from in here, as root.
    meta skuid root meta l4proto { tcp, udp } th dport 53 accept
$allowed
$blocked
  }
  chain input {
    type filter hook input priority filter; policy drop;
    iifname "lo" accept
    ct state established,related accept
    icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert, nd-router-advert } accept
  }
}
RULES
}

export FLOW_FIREWALL_STATE FLOW_REPL_NETWORK_STATE=$repl_network
if ruleset | nft -f -; then
  case $FLOW_ALLOW_LAN in
    "")  FLOW_FIREWALL_STATE="on" ;;
    all) FLOW_FIREWALL_STATE="off"; say "FLOW_ALLOW_LAN=all: the local network is reachable" ;;
    *)   FLOW_FIREWALL_STATE="on, except for $FLOW_ALLOW_LAN" ;;
  esac
elif [[ $FLOW_ALLOW_LAN == all && $repl_network == on ]]; then
  FLOW_FIREWALL_STATE="off"
else
  say "The firewall could not be set up, so the sandbox will not start. The container needs"
  say "NET_ADMIN and a kernel with nf_tables. To run without protection for your local"
  say "network, set FLOW_ALLOW_LAN=all."
  exit 1
fi

# -- daemon --------------------------------------------------------------------------------

# Nothing after this point can change the firewall again.
exec setpriv --bounding-set=-net_admin,-setpcap --inh-caps=-all \
  python -Im flow.sandbox.daemon
