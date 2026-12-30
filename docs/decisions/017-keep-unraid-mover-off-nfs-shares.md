# Keep the Unraid Mover Off NFS-Mounted Shares

- **Status:** Accepted
- **Date:** 2026-12-30
- **Decision:** A Nezuko share that pods mount over NFS writes straight to the array and does not
  use the mover

## Context and Problem Statement

Unraid's mover relocates files from the SSD cache to the array every night. A file or folder on a
user share gets a different file ID when the disk that holds it changes, and an NFS client that
still holds the old ID gets a stale file handle. SABnzbd mounted the incomplete downloads folder
directly, and its logs show new downloads failing every day from 2026-12-06 to 2026-12-30, although
some succeeded.

The `media` share began using the cache on 2026-12-06 so that downloads would not wake array drives.
Mounting only the top folder of the share lowers the risk but does not remove it: the mover can also
remove that folder from the cache once it is empty, as it did with `s3` on 2026-12-27.

## Considered Options

- **Write NFS-mounted shares straight to the array** - The mover never touches them
- **Keep the cache and set `fuse_remember=-1`** - Already set on Nezuko when the failure occurred
- **Keep the cache and disable hard link support** - Some users report that it helps, but torrent
  imports become full copies
- **SMB instead of NFS** - Clients stop recognizing hard links, and user reports are mixed
- **ZFS instead of the array** - File IDs stay stable, but the drives in a group spin together

## Decision Outcome

Chosen option: **Write NFS-mounted shares straight to the array**, because it removes the cause
without losing hard links or independent drive sleep.

- `media` uses the array as primary storage, with no secondary storage. `photos`, the other share
  that pods mount, already does.
- `s3` and `timemachine` keep the cache and the mover. Pods reach `s3` data through Garage's API,
  and no pod mounts `timemachine`.
- The `s3` share is not exported over NFS, so nothing can mount it by mistake.

## Consequences

- Good, because the mover can no longer invalidate a pod's NFS mount
- Good, because the main saving of the cache remains: `s3` writes no longer keep disk1 and both
  parity drives awake
- Bad, because each download wakes the target disk and both parity drives, about 15W while they spin
- Bad, because stale handles can have other causes, such as an array restart. The `NfsMountStale`
  alert covers the `media` share.

## References

- [ADR-005: NFS for SABnzbd incomplete downloads][adr-005]
- [Unraid forum: NFSv4 stale file handles with the mover][forum]
- [Mover removing a share's top folder][uuz]

[adr-005]: 005-sabnzbd-nfs-incomplete-downloads.md
[forum]: https://forums.unraid.net/topic/187434-nfsv4-stale-file-handles-mover-ssd-cache-and-hard-links
[uuz]: https://blog.uuz.moe/2026/09/unraid-nfs-stale-file-handle-mover
