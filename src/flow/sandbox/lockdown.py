"""Take kernel attack surface away from the process that runs model-written code.

The container is the outer wall, and the REPL already runs as an unprivileged user without
capabilities. The container's seccomp profile must allow user namespaces, because Chrome
builds its own sandbox from them. Agent code has no such need, so it loses them here,
together with ptrace, io_uring, bpf and similar calls. The filter is inherited by every
child process and cannot be removed.
"""

from __future__ import annotations

import errno
import resource
import sys

NAMESPACE_FLAGS = (
    0x00000080,  # CLONE_NEWTIME
    0x00020000,  # CLONE_NEWNS
    0x02000000,  # CLONE_NEWCGROUP
    0x04000000,  # CLONE_NEWUTS
    0x08000000,  # CLONE_NEWIPC
    0x10000000,  # CLONE_NEWUSER
    0x20000000,  # CLONE_NEWPID
    0x40000000,  # CLONE_NEWNET
)

DENIED = (
    "acct", "add_key", "bpf", "chroot", "fanotify_init", "fsconfig", "fsmount", "fsopen", "fspick",
    "init_module", "finit_module", "delete_module", "io_uring_enter", "io_uring_register",
    "io_uring_setup", "kcmp", "kexec_file_load", "kexec_load", "keyctl", "mount", "mount_setattr",
    "move_mount", "name_to_handle_at", "open_by_handle_at", "open_tree", "perf_event_open",
    "pidfd_getfd", "pivot_root", "process_vm_readv", "process_vm_writev", "ptrace", "quotactl",
    "reboot", "request_key", "setns", "swapoff", "swapon", "umount2", "unshare", "userfaultfd",
)  # fmt: skip


def limit_resources() -> None:
    def lower(which: int, value: int) -> None:
        _, hard = resource.getrlimit(which)
        value = value if hard == resource.RLIM_INFINITY else min(value, hard)
        resource.setrlimit(which, (value, value))

    lower(resource.RLIMIT_CORE, 0)
    lower(resource.RLIMIT_NOFILE, 4096)
    lower(resource.RLIMIT_FSIZE, 4 * 1024**3)


def filter_syscalls() -> None:
    if sys.platform != "linux":
        return  # somebody works on Flow on a Mac. The sandbox itself always runs on Linux.
    import pyseccomp as seccomp

    # Loading the filter also sets no_new_privs, so setuid binaries stop working.
    rules = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
    deny = seccomp.ERRNO(errno.EPERM)
    for name in DENIED:
        try:
            rules.add_rule(deny, name)
        except (OSError, RuntimeError, ValueError):
            continue  # this architecture or libseccomp does not know the call
    for flag in NAMESPACE_FLAGS:
        rules.add_rule(deny, "clone", seccomp.Arg(0, seccomp.MASKED_EQ, flag, flag))
    # clone3 passes its flags in memory, where seccomp cannot see them. ENOSYS makes libc
    # fall back to clone.
    rules.add_rule(seccomp.ERRNO(errno.ENOSYS), "clone3")
    rules.load()


def apply() -> None:
    limit_resources()
    filter_syscalls()
