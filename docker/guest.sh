#!/bin/bash
# The first program in the virtual machine. It does there what Docker does for a container, and
# then starts the same sandbox. See src/flow/sandbox/machine.py.
set -uo pipefail
set -a
source /usr/local/lib/flow/environment # what the image sets
set +a

mounted() { mountpoint -q "$1"; }
mounted /proc || mount -t proc -o nosuid,nodev,noexec proc /proc
mounted /sys || mount -t sysfs -o nosuid,nodev,noexec,ro sysfs /sys
mounted /dev || mount -t devtmpfs -o nosuid,mode=0755 devtmpfs /dev
mounted /run || mount -t tmpfs -o nosuid,nodev,mode=0755 tmpfs /run
mkdir -p /dev/pts /dev/shm /run/flow/control /run/flow/policies
mounted /dev/pts || mount -t devpts -o nosuid,noexec,gid=5,mode=620,ptmxmode=666 devpts /dev/pts
mounted /dev/shm || mount -t tmpfs -o nosuid,nodev,mode=1777 tmpfs /dev/shm
mount -t tmpfs -o nosuid,nodev,mode=1777,size=50% tmpfs /tmp

for module in virtio_net virtio_balloon virtio_rng qemu_fw_cfg nf_tables; do modprobe -q "$module"; done
while IFS= read -r line; do
  [[ $line == [A-Z]*=* ]] && export "${line?}"
done < /sys/firmware/qemu_fw_cfg/by_name/opt/flow/settings/raw

# QEMU is the router and the name server of this small network. It has no other computers.
echo "nameserver 10.0.2.3" > /run/resolv.conf
echo "127.0.0.1 localhost" > /run/hosts
for file in resolv.conf hosts; do mount --bind "/run/$file" "/etc/$file"; done
echo flow > /proc/sys/kernel/hostname
ip link set lo up
ip address add 10.0.2.15/24 dev eth0 && ip link set eth0 up && ip route add default via 10.0.2.2

# As many programs as the container may have, and nothing that helps to attack a kernel.
for setting in kernel/threads-max=8192 kernel/dmesg_restrict=1 kernel/kptr_restrict=2 \
  kernel/yama/ptrace_scope=1 vm/panic_on_oom=0; do
  { echo "${setting#*=}" > "/proc/sys/${setting%%=*}"; } 2>/dev/null
done

# The disk has everything that is to stay. Nobody gets to it by this path, only by those below, which
# are open to some.
mkdir -p -m 0700 /run/disk
mkdir /run/disk/all
if mount -o nosuid,nodev,discard /dev/vdb /run/disk/all; then
  for pair in profile:/data/profile browsers:/data/browsers workspace:/private/workspace \
    without-logins:/without-logins people:/people chrome:/chrome; do
    mkdir -p "/run/disk/all/${pair%%:*}"
    mount --bind "/run/disk/all/${pair%%:*}" "${pair#*:}"
  done

  python -Im flow.sandbox.relay &
  # The same rights as the container, and no way to get more.
  rights=-all
  for right in net_admin setpcap setuid setgid kill chown fowner fsetid dac_override; do
    rights+=",+$right"
  done
  setpriv --bounding-set="$rights" --inh-caps=-all --no-new-privs tini -s -- flow-sandbox &
  sandbox=$!
  wait -n # either the sandbox has ended, or the relay, because Flow is to stop

  kill -TERM "$sandbox" 2>/dev/null
  for _ in {1..50}; do kill -0 "$sandbox" 2>/dev/null || break; sleep 0.1; done
else
  echo "flow-guest: the disk cannot be read" >&2
fi

kill -KILL -1 2>/dev/null
sync
umount -a -t ext4 2>/dev/null
python -Ic "import ctypes; ctypes.CDLL(None).reboot(0x4321fedc)" # off
