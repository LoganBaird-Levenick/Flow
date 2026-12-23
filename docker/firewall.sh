#!/bin/bash
# The firewall around everything that runs in here, for the sandbox and for the virtual machine that
# it may run in. Needs NET_ADMIN, and the function `say`.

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

# In a virtual machine, the server comes in by the network, see relay.py. Nobody else does.
relay=7861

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
$(if [[ -n ${FLOW_VM:-} ]]; then
    echo "ip daddr { 10.0.2.2, 10.0.2.15 } tcp dport $relay meta skuid != root reject"
  fi)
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
$(if [[ -n ${FLOW_VM:-} ]]; then echo "ip saddr 10.0.2.2 tcp dport $relay accept"; fi)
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
