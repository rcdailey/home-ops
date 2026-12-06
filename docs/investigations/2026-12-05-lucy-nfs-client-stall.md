# Lucy NFS Client Stall During a Server-Side Copy

- **Date:** 2026-12-05
- **Status:** UNRESOLVED

## Summary

At about 09:53 UTC on 2026-12-05, the kernel NFS client on lucy stopped completing requests to
Nezuko and never recovered. OpenCloud, which keeps all of its state on NFS, returned HTTP 500 for
more than a day before the user noticed; no alert fired. The stall began while SABnzbd on nami ran a
23-minute NFSv4.2 server-side copy of a movie owned by radarr-4k, which runs on lucy. A reboot of
lucy restored service. A controlled reproduction of a similar copy slowed lucy but did not stall it,
so the trigger and the kernel defect remain unknown.

## Symptoms

- OpenCloud served its last normal request at 09:50:57 UTC. From 09:51:27 every role lookup timed
  out after 30 seconds. "failed to get consumer" errors (search, postprocessing) repeated every 5
  seconds, about 41,000 times, and NATS logged "JetStream API info queue limit reached" four times.
- OpenCloud memory grew from about 180 MiB to 616 MiB (limit 1 GiB). Its process had 3,517 threads;
  80 of 80 sampled threads were in state D in `rpc_wait_bit_killable`, waiting for an NFS reply.
- `kubectl exec` into OpenCloud and radarr-4k (the two NFS pods on lucy) hung before any process
  started. Exec into a non-NFS pod on lucy worked.
- radarr-4k log volume dropped from about 100 lines per 6 hours to about 4. Its RSS sync started
  09:55:01 and never finished.
- kubelet on lucy failed its health check and restarted once at 2026-12-06 04:38 UTC, most likely as
  a consequence.
- The only alerts between 2026-12-05 09:00 and 2026-12-06 15:00 UTC were PlexCreditsDetectionSkipped
  and one PodNotReady (2026-12-06 08:15 UTC, not attributed). Nothing fired for the stall, the
  kubelet restart, or OpenCloud's 500s.

## Investigation

### Scope: one node

NFS kept working from every other node: immich, sonarr, qbittorrent (hanekawa), radarr-anime, silo
(marin), radarr, sabnzbd (nami), plex (sakura). `stat` on NFS paths returned immediately there. The
nightly nfs-offsite job (10:00 UTC, on sakura) read `/mnt/user/opencloud` successfully on both
2026-12-05 and 2026-12-06. No deploys or pod restarts happened near the hang.

### Client state on lucy

All nodes run Talos v1.14.7 with kernel 6.18.65-talos. Lucy's NIC is a USB r8152 adapter
(`enp57s0u1`) in a single-member bond0. Mount options:
`nfs4 vers=4.2, hard, proto=tcp, timeo=600, retrans=2, rsize/wsize=1048576`, no `noac`.

- `nfs_client_rpc_count_total` for lucy fell to 0 between 09:52 and 09:54 UTC and stayed there.
  Hanekawa and nami had heavy NFS traffic from 09:40 to 09:48 UTC that ended before lucy stopped.
  Lucy's operations (GETATTR, STATFS from radarr-4k disk-space checks, OPEN_NOATTR and DELEGRETURN
  from OpenCloud) fell from about 150 per minute to 92 at 09:51, 51 at 09:53, 7 at 09:54, then 0.

- mountstats at about 14:55 UTC on 2026-12-06: `lease_expired=104425`, so the last lease renewal was
  about 09:53 UTC on 2026-12-05. The xprt line `tcp 0 0 2 0 0 841077 825572 ...` showed 2 connects
  in 5 days and frozen counters. Its source port 0 and the 15,505 gap between sends and receives are
  not stall markers: a healthy sakura transport on 2026-12-06 showed port 0 and a gap of 6,375 while
  connected on port 917.

- sunrpc sysfs: `xprt_state` was `BOUND` only (neither CONNECTED nor CONNECTING), `srcaddr` and
  `xprt_info` read `<closed>`, and `queue_len` was 9065 tasks.

- No TCP socket from lucy to 192.168.1.58:2049 existed, not even SYN_SENT. A fresh TCP connect from
  lucy to port 2049 succeeded, so the network path worked.

- No NFSv4 state manager thread (`192.168.1.58-manager`) existed. rpciod, xprtiod, and nfsiod were
  idle rescuer threads.

- Sampled stack, innermost first:

  ```txt
  rpc_wait_bit_killable <- __rpc_execute <- rpc_run_task <- nfs4_proc_getattr
  <- __nfs_revalidate_inode <- nfs_access_get_cached <- nfs_permission <- link_path_walk
  ```

- Lucy never attempted recovery: no TEST_STATEID, FREE_STATEID, BIND_CONN_TO_SESSION,
  CREATE_SESSION, DESTROY_SESSION, or EXCHANGE_ID operations on 2026-12-05.

- Completed operations in mountstats show no timeouts or errors, and the NFS4ERR_DELAY retry counter
  (`delay` in the events line) is 0 on both mounts. The stuck requests never completed, so they do
  not appear in per-operation statistics.

- The kernel log had no "server not responding", hung task, or "blocked for more than" message. It
  had "NFS: server 192.168.1.58 error: fileid changed" six times from 2026-12-01 to 2026-12-03, none
  near the hang. No link or USB event since 2026-12-03. Cilium "Setting qdisc" at 09:47:47 is a
  30-minute periodic message on every node.

- Memory was not a factor: kthreadd idle (state S), MemAvailable about 21 GB of 32 GB, Dirty and
  Writeback near zero. The only D-state processes on the node were user tasks in
  `rpc_wait_bit_killable`; no kernel worker was blocked. The queued tasks were waiting for a wakeup
  that never came.

- Recovery without a reboot was not possible: sysfs `xprt_state` offline and remove refuse the main
  transport, and Talos has no shell to run `umount -f`. Diagnostic execs left two `runc init`
  processes and one `ls /media` stuck in state D.

### Server state on Nezuko

Nezuko runs Unraid 7.4.1 (kernel 6.18.64-Unraid), up since 2026-11-27, and exports `/mnt/user`
through shfs, Unraid's FUSE user-share filesystem.

- `/proc/fs/nfsd/clients/` listed nami, marin, hanekawa, and sakura, all renewing. Lucy had no
  client record; the server had expired it. `ss` showed NFS connections from the four healthy nodes
  only.
- `node_netstat_Tcp_CurrEstab` dropped from 6 to 5 at about 09:58 to 10:00 UTC, about 6 minutes
  after lucy's last request, and `Tcp_OutRsts` stayed 0. This fits nfsd closing an idle connection
  after lucy stopped sending, which would mean lucy's TCP connection was still up when its client
  stopped. Not confirmed per connection.
- Syslog and dmesg had nothing from 09:31 to 10:00 UTC besides disk spin-down and SMART reads.
  `nfsdcltrack ... v4_end_grace: Device or resource busy` appears at node reboots and some 04:00 CST
  runs, not on 2026-12-05.

### Trigger lead: SABnzbd server-side copy

- At 09:24 UTC radarr-4k sent a 2160p remux of Ace Ventura to SABnzbd on nami. Download writes ran
  until 09:47:12. At 09:47:13 the unpack finished and SABnzbd began moving the file from
  `/incomplete` (an NFS mount of `/mnt/user/media/.usenet/incomplete`) to `/media/.usenet/complete`
  (an NFS mount of `/mnt/user/media`). The move finished at 10:10:43, 23 minutes later.
- nami's WRITE and COMMIT operations stopped at 09:48, with no READ or WRITE afterwards and one COPY
  at about 09:48. The move ran as an NFSv4.2 server-side COPY (`copy_file_range`), so Nezuko copied
  the data itself.
- During the move Nezuko's nfsd read and write rates were near zero from 09:50 to 10:00, and
  `node_procs_blocked` rose from 0 to 6-19 between 09:48 and 10:12. No memory pressure (12.7 of 14.8
  GiB available).
- Nezuko kept serving other nodes. Completed non-STATFS operations per 2 minutes from 09:50 to 10:10
  UTC: hanekawa 18 to 908, marin about 10, nami 4 to 1663, sakura up to 20,382 from 10:02. The copy
  did not freeze nfsd or shfs globally; only lucy stopped.
- Copies are routine and normally harmless to lucy: about 70 server-side copies from nami and marin
  ran between 2026-12-01 and 2026-12-05 09:00, and lucy's operation rate never fell below 1 per
  second in any hour. `node_procs_blocked` above 4 on Nezuko is also routine.
- SABnzbd move durations from 2026-12-01 to 2026-12-05 were almost all under 4 minutes. The longest
  others were Now You See Me 2 (7.5 minutes) and Cowboys & Aliens (10 minutes), both 1080p movies
  owned by radarr on nami, the same node as SABnzbd. Ace Ventura (23 minutes) was the longest, and
  the only long copy whose owning app ran on another node (radarr-4k on lucy). radarr-4k's
  per-minute activity during the move is logged only at debug level, so the logs cannot show which
  paths it touched.

### NFS client metrics mislabel COPY

The OpenTelemetry NFS client metrics report each completed COPY under
`nfs_operation_name="OFFLOAD_CANCEL"`, and `COPY` always reads 0. nami's `/proc/self/mountstats`
shows `COPY: 62` (average execute about 19 ms, the asynchronous reply) and `OFFLOAD_CANCEL: 0`.
Earlier operations in the kernel's list (GETATTR, DELEGRETURN, OPEN_NOATTR, STATFS) match
`/proc/net/rpc/nfs`, so the shift affects operations near the end of the list. Read COPY counts from
mountstats or `/proc/net/rpc/nfs`, not from the metric name. Upstream tracks this as
[opentelemetry-collector-contrib#53865][otel-53865].

A separate upstream bug, [opentelemetry-collector-contrib#53167][otel-53167], reports that a hung
hard NFS mount blocks every host metrics scraper. It did not affect this incident: lucy's host
metrics arrived every 20 seconds throughout the stall.

### Upstream search

- No kernel commit, linux-nfs report, kernel bugzilla entry, or Talos issue matches a client that
  stops sending with no state manager and no reconnect. Two passes over linux-nfs (2025 to 2026)
  found only near-matches with a different state: an `nfs4_drain_slot_tbl` hang with a Windows
  server (state manager present and blocked, TCP up), a 2025-12-30 RFC about state manager thread
  creation blocked by kthreadd in reclaim (ruled out on lucy, see above), an NFSv4.0 OPEN_CONFIRM
  RFC, a hibernation series, and a session trunking fix for two transports.
- 6.18.y logs since 2025-06 for `nfs4state.c`, `nfs4proc.c`, `nfs4session.c`, `nfs4client.c`,
  `nfs4renewd.c`, `xprt.c`, `xprtsock.c`, `clnt.c`, and `sched.c`, plus the NFS and SUNRPC commits
  in 6.18.66 and 6.18.67, contain nothing that matches. `9bb3baa9` (renewals after server boot) and
  `bf75ad09` (CREATE_SESSION mount hang) are already in 6.18. `9d84719d` (request-scoped
  disconnects) is mainline 7.4-rc only, has no stable tag, and targets flexfiles I/O cancel on
  multi-transport clients. Mainline coverage beyond `nfs4state.c` was thin.
- Talos v1.13.13 and v1.14.7 both ship 6.18.65; no Talos release with a newer 6.18.y was found.
- nfsd runs each asynchronous copy in its own "copy thread" kthread, in 4 MiB chunks, and falls back
  to splice for FUSE filesystems such as shfs. OFFLOAD_CANCEL stops that kthread and waits for it
  from the nfsd thread that handles the cancel. The Linux client holds the destination inode lock
  during each COPY attempt and waits for a CB_OFFLOAD callback. Upstream commit `adcc0aef` notes
  that after a transport disconnect during an asynchronous COPY "there's a good chance the client
  will never get the completing CB_OFFLOAD". That applies to the copying client (nami), not to a
  third client.
- A 6.18.y regression where an asynchronous COPY never completes (all-zero CB_OFFLOAD stateid,
  reported on 6.18.55) is fixed in 6.18.58 and later, including Nezuko's 6.18.64.
- No report describes another client stalling because of a server-side copy. Unraid forum threads
  describe nfsd stuck in D state on `/mnt/user` exports and shfs hangs on 6.12.x.
- Linux clients have no mount option to disable COPY; `vers=4.1` avoids it. The nfsd parameter
  `inter_copy_offload_enable` covers only server-to-server copies.

### Reproduction (2026-12-06)

Lucy was rebooted, which restored OpenCloud, then cordoned with OpenCloud moved to sakura. A test
pod on lucy ran `stat` and `listdir` on the copy destination plus small file writes and reads in the
same share every 0.5 seconds. A test pod on nami ran `mv` of a 53.7 GB file between two NFS mounts
of `/mnt/user/media`, the same mount layout SABnzbd uses, which produced a server-side COPY.

- The copy ran from 18:24:00 to 18:44:34 UTC (20.5 minutes, about 44 MB/s).
- Lucy's transport stayed `CONNECTED BOUND` in all 80 samples, `queue_len` stayed 0 to 1, and its
  request count rose throughout. Small file writes repeatedly took 11 to 47 seconds each (38 slow
  operations), but every operation completed. Latency returned to normal within 20 seconds of the
  copy ending.
- On Nezuko up to 24 of 128 nfsd threads waited in state D in `fuse_file_write_iter` (shfs) during
  the copy, and the copy thread waited in `request_wait_answer` (FUSE). All of them cleared after
  the copy.
- After the test both files (source and destination, 53.7 GB each) stayed on disk11 and disk12 as
  `.fuse_hidden*` files, held open by the shfs process more than 7 minutes after deletion, with no
  NFSv4 state left for nami. shfs had released them by 19:14 UTC, and the directory was then
  removed. No other `.fuse_hidden` files exist in the media or opencloud shares, so SABnzbd's copies
  since 2026-11-27 left none.

## Root Cause

Unknown. Lucy's NFSv4.2 client in kernel 6.18.65 stopped sending requests while, most likely, its
TCP connection was still up. It never started state recovery or reconnected after the server closed
the idle connection, and the server then expired its client record. This points at a client-side
NFSv4 or SUNRPC defect, not Nezuko or the network.

The stall started during a long server-side copy for an app on lucy, but the reproduction showed
that such a copy only slows another client: shfs makes its writes wait behind the copy. Something in
addition to the copy is needed to break the client, and that factor was not found. This is the first
occurrence seen since NFS client metrics started on 2026-11-27.

## Resolution

Lucy was rebooted on 2026-12-06, which restored OpenCloud and radarr-4k. No code or configuration
changed. Revisiting needs live evidence from a future stall (sunrpc sysfs state, mountstats, task
stacks) before a reboot, and detection that fires in minutes instead of a day.

Detection added afterward: the `nfs-check` DaemonSet and the `NfsClientStalled` alert (commit
`3f26fd8a`) record each node's NFS transport counters and alert within minutes, and `hops node nfs`
(commit `94cad465`) captures the client state before a reboot.

## Lessons Learned

- `NfsProbeFailed` probes Nezuko's TCP port from blackbox-exporter, so it cannot see one node's
  client stalling. The signal exists: `nfs_client_rpc_count_total` per node fell to 0 for lucy while
  other nodes kept their baseline (marin about 1.2 per second, lucy normally about 2). A zero rate
  alone is ambiguous: lucy (2026-11-27 to 2026-12-01) and sakura (2026-12-01 to 2026-12-03) also
  reported zero, most likely while they had no NFS mounts. An NFSv4 mount renews its lease about
  every 60 seconds even when idle.
- OpenCloud's liveness check (`/status.php`) touches neither NATS nor storage, so the pod looked
  healthy throughout.
- Hard NFS mounts do not recover from a stuck client, which the 2025-10-26 investigation also
  recorded. Single-node NFS hangs happened before on marin in 2025 and were not explained.

## References

- [NFS connection hang and network flapping (2025-10-26)][nfs-hang-2025]
- [Plex timeout investigation, marin NFS hang (2025-10-20)][plex-timeout]
- [Shield buffering and NFS client metrics (2026-11-26)][shield-drops]
- [NFS scraper maps NFSv4 operations to wrong names][otel-53865]
- [Unresponsive hard NFS mount blocks all host metrics scrapers][otel-53167]

[nfs-hang-2025]: ./2025-10-26-nfs-connection-hang-network-flapping.md
[plex-timeout]: ./2025-10-20-plex-timeout-investigation.md
[shield-drops]: ./2026-11-26-shield-buffering-switch-egress-drops.md
[otel-53865]: https://github.com/open-telemetry/opentelemetry-collector-contrib/issues/53865
[otel-53167]: https://github.com/open-telemetry/opentelemetry-collector-contrib/issues/53167
