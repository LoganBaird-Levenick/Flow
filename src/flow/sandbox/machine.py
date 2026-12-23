"""The sandbox in a virtual machine: ./flow up --vm

A container shares the kernel with the computer it runs on. Here, the sandbox gets a kernel of its
own, in a small virtual machine. QEMU, which provides that, is an ordinary program without any
rights in the container that otherwise is the sandbox. The firewall of this container is around it,
and the virtual machine has its own one inside.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import platform
import secrets
import signal
import sys
import tempfile
from pathlib import Path

from .memory import available
from .relay import ADDRESS, PORT, Outside

log = logging.getLogger("flow.machine")

IMAGE = Path("/usr/local/share/flow-machine")  # kernel, initrd, root file system
DISK = Path("/machine/data.img")
FOR_QEMU = 400 * 1024 * 1024  # what it needs itself, besides the memory of the virtual machine
KVM_VERSION = 0xAE00  # KVM_GET_API_VERSION
SHUTDOWN_S = 8  # Docker waits for ten


def has_kvm(device: str = "/dev/kvm") -> bool:
    """Can the processor run it itself? Otherwise every step is imitated, which is very slow."""
    try:
        with open(device, "rb+", buffering=0) as file:
            return fcntl.ioctl(file, KVM_VERSION) == 12
    except OSError:
        return False


def settings_for_inside(environment: dict[str, str]) -> str:
    """What the user has set for the sandbox is for the virtual machine."""
    lines = (
        f"{name}={value}" for name, value in sorted(environment.items())
        if (name.startswith("FLOW_") and not name.startswith("FLOW_VM_")) or name == "TZ"
        if value and "\n" not in value
    )  # fmt: skip
    return "".join(f"{line}\n" for line in lines) + "FLOW_VM=1\n"


def command(
    memory: int, processors: int, kvm: bool, given: Path, system: str = ""
) -> list[str]:  # fmt: skip
    """The call of QEMU. `given` is a folder with the files `key` and `settings`."""
    arm = (system or platform.machine()) in ("aarch64", "arm64")
    program = "qemu-system-aarch64" if arm else "qemu-system-x86_64"
    machine = "virt,gic-version=max" if arm else "q35,smbus=off,vmport=off,i8042=off"
    kernel = (
        "root=/dev/vda rootfstype=erofs ro init=/usr/local/bin/flow-guest net.ifnames=0 "
        f"console={'ttyAMA0' if arm else 'ttyS0'} quiet loglevel=3 panic=-1"
    )
    return [
        program, "-nodefaults", "-no-user-config", "-no-reboot", "-display", "none",
        "-machine", f"{machine},accel={'kvm' if kvm else 'tcg'}",
        "-cpu", "host" if kvm else "max",
        "-smp", str(processors), "-m", f"{memory // (1024 * 1024)}M",
        "-kernel", f"{IMAGE}/kernel", "-initrd", f"{IMAGE}/initrd", "-append", kernel,
        "-drive", f"file={IMAGE}/root.erofs,if=none,id=root,format=raw,readonly=on",
        "-device", "virtio-blk-pci,drive=root",
        "-drive", f"file={DISK},if=none,id=data,format=raw,discard=unmap,detect-zeroes=unmap",
        "-device", "virtio-blk-pci,drive=data",
        # Its connections are made by QEMU, as this user. The firewall outside applies to them.
        "-netdev", f"user,id=net,ipv6=off,hostfwd=tcp:127.0.0.1:{PORT}-{ADDRESS}:{PORT}",
        "-device", "virtio-net-pci,netdev=net,romfile=",
        "-device", "virtio-rng-pci",
        "-device", "virtio-balloon-pci,free-page-reporting=on",  # gives unused memory back
        "-fw_cfg", f"name=opt/flow/key,file={given}/key",
        "-fw_cfg", f"name=opt/flow/settings,file={given}/settings",
        "-chardev", "stdio,id=log,signal=off", "-serial", "chardev:log",
        "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
    ]  # fmt: skip


async def run() -> int:
    kvm = has_kvm()
    if not kvm:
        log.warning(
            "This computer offers no virtualization to containers (/dev/kvm), so the processor is "
            "imitated. That is only good for trying it out: everything takes many times as long."
        )
    memory = max(1024 * 1024 * 1024, available() - FOR_QEMU)
    processors = int(os.environ.get("FLOW_VM_CPUS") or min(16, len(os.sched_getaffinity(0))))
    key = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory() as folder:
        given = Path(folder)
        (given / "key").write_text(key)
        (given / "settings").write_text(settings_for_inside(dict(os.environ)))
        qemu = await asyncio.create_subprocess_exec(
            *command(memory, processors, kvm, given), stdin=asyncio.subprocess.DEVNULL
        )
        outside = Outside(Path(os.environ.get("FLOW_CONTROL_DIR", "/run/flow/control")), key)
        relay = asyncio.create_task(outside.run())
        asked = asyncio.Event()
        for number in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(number, asked.set)
        ended, stopping = (asyncio.create_task(one) for one in (qemu.wait(), asked.wait()))
        await asyncio.wait({ended, stopping}, return_when=asyncio.FIRST_COMPLETED)
        if asked.is_set():
            await outside.stop()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(ended), SHUTDOWN_S)
        relay.cancel()
        if qemu.returncode is None:
            qemu.terminate()
        await ended
    if not asked.is_set():
        log.error("The virtual machine has stopped (%s)", qemu.returncode)
    return 0 if asked.is_set() else 1


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    os.umask(0o007)
    return asyncio.run(run())


if __name__ == "__main__":
    sys.exit(main())
