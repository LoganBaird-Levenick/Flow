#!/bin/bash
# The container around the virtual machine: prepares its disk and the firewall as root, then starts
# QEMU as a user without any rights.
set -euo pipefail

say() { echo "flow-machine: $*" >&2; }

disk=/machine/data.img
if [[ ! -s $disk ]]; then
  say "making a disk for the virtual machine, with the files and logins that Flow has so far"
  rm -f "$disk.new"
  truncate --size "${FLOW_VM_DISK:-64G}" "$disk.new" # only takes as much space as is in use
  mkfs.ext4 -q -F -m 0 -L flow -d /before "$disk.new" \
    || { say "They do not fit. Set FLOW_VM_DISK to more than 64G."; exit 1; }
  mv "$disk.new" "$disk"
fi
chown machine:machine /machine "$disk"

# What an earlier sandbox has left there. The folder belongs to the group of the server.
rm -rf -- /run/flow/control/*
install -d -o machine -g flow -m 2710 /run/flow/control

source /usr/local/lib/flow/firewall.sh

groups=$(id -G machine | tr ' ' ',')
if [[ -c /dev/kvm ]]; then groups+=",$(stat -c %g /dev/kvm)"; fi
exec setpriv --reuid=machine --regid=machine --groups="$groups" \
  --bounding-set=-all --inh-caps=-all --no-new-privs \
  tini -- python -Im flow.sandbox.machine
