"""Offline, synthetic-only ACL transition; no command-line entrypoint.

Caller must stop all readers/writers except the trusted migration actor,
prevent new activations, preserve root-owned inventory/rollback evidence
and qualify the dedicated mount separately. A crash is NOT auto-repaired.
"""
from contextlib import ExitStack
import os
import stat

from tools import visual_preview as vp
from tools.visual_preview_access import Access, ACCESS, attribute, acl_bytes
from tools.visual_preview_local_store import Store, entries


def transition(store, access, *, rollback=False):
    """Change only ACLs on a complete synthetic inventory under stable lock.

    Root ACL is granted last, revoked first. No content/owner/inode changes.
    If an exception occurs, revert only verified inodes touched by this call.
    Mixed policy after interruption refuses both ordinary reader and writer.
    Root-owned evidence and manual recovery remain required for power loss.
    """
    vp.require(type(access) is Access and (store.access == access if rollback else store.access is None),
               "wrong ACL transition direction")
    access.actor(write=True)
    with store._locked() as (fd, dev, state), ExitStack() as stack:
        now = store.clock()
        ledger, _, _ = store._inventory(fd, dev, state, now)
        vp.require(ledger["mode"] == "synthetic-test", "historical store cannot use synthetic ACL migration")
        nodes = []
        def walk(parent, depth):
            vp.require(depth <= 4 and len(nodes) < 512, "transition inventory exceeds limits")
            nodes.append((parent, True))
            for name in sorted(entries(parent)):
                s = os.stat(name, dir_fd=parent, follow_symlinks=False)
                is_dir = stat.S_ISDIR(s.st_mode)
                vp.require(is_dir or stat.S_ISREG(s.st_mode), "unexpected transition file")
                f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK |
                            (os.O_DIRECTORY if is_dir else 0), dir_fd=parent)
                stack.callback(os.close, f)
                actual = os.fstat(f)
                vp.require((s.st_dev,s.st_ino)==(actual.st_dev,actual.st_ino),"transition inode changed")
                if is_dir:
                    walk(f, depth+1)
                else:
                    nodes.append((f, False))
                vp.require(len(nodes)<=512,"transition inventory exceeds limits")
        walk(fd,0)
        check = access.check if rollback else access.check_private
        for f,is_dir in nodes:
            check(f,dev,directory=is_dir)
        def grant(f,is_dir):
            access.grant_new(f,dev,directory=is_dir)
        def revoke(f,is_dir):
            access.check(f,dev,directory=is_dir)
            # Removing a named ACL alone preserves its group-class mask
            # as mode bits. Remove effective read access first, then ACL.
            os.fchmod(f, 0o700 if is_dir else 0o600)
            os.removexattr(f,ACCESS)
            access.check_private(f,dev,directory=is_dir)
            os.fsync(f)
        operation = revoke if rollback else grant
        restore = grant if rollback else revoke
        changed=[]
        ordered=nodes if rollback else list(reversed(nodes))
        try:
            for f,is_dir in ordered:
                # Record before applying so a failure after setxattr/fsync is recoverable.
                changed.append((f,is_dir))
                operation(f,is_dir)
            other=Store(store.root,clock=store.clock,volume_policy=store.volume_policy,
                        access=None if rollback else access)
            other._inventory(fd,dev,state,now)
        except Exception:
            for f,is_dir in reversed(changed):
                # If operation did not change the inode, do not mutate it.
                try:
                    check(f,dev,directory=is_dir)
                except vp.PreviewError:
                    if rollback:
                        raw = bytearray(acl_bytes(access.reader_uid,is_dir))
                        raw[30:32] = bytes(2)  # ACL_MASK permissions
                        if attribute(f,ACCESS) == bytes(raw):
                            os.removexattr(f,ACCESS)
                            access.check_private(f,dev,directory=is_dir)
                    restore(f,is_dir)
            raise
        return len(nodes)
