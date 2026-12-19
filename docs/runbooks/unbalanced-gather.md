# Unbalanced gather

The gather job consolidates TV shows, anime, and movies that are split across Nezuko's array disks,
one item at a time, through the [Unbalanced][unbalanced] plugin on Nezuko. It runs as the
`unbalanced-gather` CronJob in the `storage` namespace every night from 01:00 to 04:00
([script][script]).

## How the job decides

Each run checks that Unbalanced is the tested version (`EXPECTED_UNBALANCED_VERSION`). When
Unbalanced is busy, the run adopts the running operation: it waits for it to end and stops it at
04:00 (at once when the run starts later). The run then skips the night when the window has ended,
while a parity check runs, or when Unbalanced's own dry-run setting is on. A dry run skips the night
instead of adopting. The run adds `--no-partial` to Unbalanced's rsync arguments when missing.

The job assumes it is Unbalanced's only client, so a running operation is one a dead pod left
behind. The Job retries up to 3 times, so a pod lost to a node reboot or eviction is replaced and
the new pod adopts its move. An operation you start in the web UI that runs into the window is
adopted and stopped at 04:00 too.

When no item is open, the job builds a queue: every Sonarr series and Radarr movie whose folder sits
on two or more data disks. Airing shows come first, then ended shows, then movies; within each
group, the most scattered and then the largest go first.

For each item, Unbalanced plans the gather. A data disk qualifies when it can take the rest of the
item and still has 1TiB free afterwards, or 3TiB when the item is airing or the disk already holds a
gathered airing show. Among qualifying disks the job prefers the youngest age group by power-on time
(under 3, 3 to 6, over 6 years, from [`disk-ages.yaml`][ages]; unknown serials count as new), then
the least copying, then the most free space left.

The chosen target is saved in `/state/state.json` before the move starts and is never replaced. At
04:00 the job stops a running gather; the next night resumes the same item to the same disk. An item
goes to the manual list when no disk qualifies, the saved target no longer does, or a copy fails or
is flagged. An item with a part on a cache pool waits for the mover.

## Operate

The job moves data (`DRY_RUN: "false"` in
`kubernetes/apps/storage/unbalanced-gather/helmrelease.yaml`). With `DRY_RUN: "true"` it only logs
what it would gather and where, and changes nothing; use that to review planning after changing the
rules. Don't open the Unbalanced web page between 01:00 and 04:00; it takes over the websocket the
job uses for commands.

Each event is one JSON log line. Find a night's events, or the manual list:

```bash
./scripts/hops.sh query logs query --app unbalanced-gather --from 24h
./scripts/hops.sh query logs query '"service.name":="unbalanced-gather" event:="item_manual"' \
  --from 30d
```

| Event                                  | Meaning                                                  |
| -------------------------------------- | -------------------------------------------------------- |
| `night_started`, `night_finished`      | Run boundaries; `night_finished` counts open items       |
| `night_skipped`                        | Run did nothing; `reason` says why                       |
| `operation_adopted`                    | Run took over an operation left running by a dead pod    |
| `queue_built`                          | Split items found                                        |
| `item_planned`, `item_resumed`         | Target chosen or reused, with bytes to copy and warnings |
| `item_done`, `item_stopped`            | Item on one disk; gather stopped at the window end       |
| `item_waiting`, `item_incomplete`      | Retried later: part on a pool, or still split after move |
| `item_manual`                          | Needs you; `reason` and `entries` say why (alerts)       |
| `rsync_args_updated`, `run_failed`     | Setting changed; run ended with an error (alerts)        |

`UnbalancedGatherFailed` and `UnbalancedGatherManualItem` alert on `run_failed` and `item_manual`.
Handle a manual item with a gather in the Unbalanced web UI outside the window; the job never picks
it up again. To clear the state, delete `/state/state.json` from the PVC with a debug pod; the next
run rebuilds the queue.

After an Unbalanced update the job fails with `run_failed` until it is tested: bump
`UNBALANCED_VERSION` in `tests/unbalanced-gather/unbalanced/Dockerfile`, run the tests below, then
bump `EXPECTED_UNBALANCED_VERSION` in the HelmRelease and in `compose.yaml`.

To refresh disk ages after adding or replacing disks, read the power-on hours (only spun-up disks
have a reading) and update `disk-ages.yaml`:

```bash
ssh nezuko 'for f in /var/local/emhttp/smart/disk*; do
  printf "%s %s\n" "${f##*/}" "$(awk "/Power_On_Hours/{print \$10}" "$f")"; done'
```

## Unbalanced behavior the job depends on

Checked against version 2026.11.07, on the fake array and in the plugin's source.

- A gather copies each folder piece with `rsync -avPR -X` plus the configured rsync arguments, then
  deletes that piece's source only after its rsync exits successfully.
- Stopping a gather kills the running rsync and ends the operation. Pieces already copied have had
  their sources deleted; the interrupted piece keeps its source, and later pieces are untouched.
- With rsync's default `-P`, the interrupted file stays on the target under its real name,
  truncated. With `--no-partial` added to the rsync arguments, rsync deletes it instead. Unraid's
  shared folder could otherwise show the truncated copy instead of the intact source until the next
  run.
- Running the same gather again copies only what is still elsewhere and finishes the move.
- rsync exit codes 23 and 13 mark a piece as flagged: its source is kept and the gather continues.
  Any other rsync failure stops the whole gather and keeps that piece's source.
- The plan's permission counts are warnings only. Unbalanced counts every file not owned by
  `nobody:users` with mode 666 or 444, which is nearly every media file on Nezuko.
- A gather can't keep hardlinks across disks: a library file hardlinked to a seeding torrent moves,
  and the torrent copy stays, using the space twice until the torrent is removed.

## Local test setup

`tests/unbalanced-gather/` runs the real Unbalanced program in Docker against a fake Unraid array
(see [ADR 016][adr]). `unbalanced/mock.py` mounts one size-limited tmpfs per fake disk and writes
the Unraid status files Unbalanced reads; the `arr` service serves Sonarr and Radarr list responses.

Sizes scale down 1024 times: a scenario's GiB are MiB on the fake disks, so a real TiB is a mock
GiB, the same as Unbalanced's fixed per-disk reserve. Scenarios live in `scenarios/`:

| Scenario        | Contents                                                                 |
| --------------- | ------------------------------------------------------------------------ |
| `basic`         | 6 disks and 5 items for trying gathers by hand                           |
| `nezuko-sample` | Nezuko's 14 disks and the 20 most scattered airing shows, about 7GiB RAM |

Start a scenario and open the web UI at `http://localhost:7090` (user `admin`, password
`MOCK_PASSWORD` in `compose.yaml`):

```bash
cd tests/unbalanced-gather
SCENARIO=nezuko-sample docker compose up -d --build --wait
```

Inspect or change the fake array with `mock` inside the container:

```bash
docker compose exec unbalanced mock layout        # files per disk, as JSON
docker compose exec unbalanced mock parity on     # pretend a parity check is running
docker compose exec unbalanced mock fill disk4 500  # use 500 scenario GiB on disk4
```

Stop it with `docker compose down -v`; each start seeds the scenario again.

Run the job against the fake array (`DRY_RUN=false` moves data on the fake disks):

```bash
docker compose run --rm gather
DRY_RUN=false docker compose run --rm gather
```

The tests seed their own scenarios and take about 5 minutes:

```bash
uv run tests/unbalanced-gather/test_gather.py
```

[unbalanced]: https://github.com/jbrodriguez/unbalance
[script]: ../../kubernetes/apps/storage/unbalanced-gather/config/gather.py
[ages]: ../../kubernetes/apps/storage/unbalanced-gather/config/disk-ages.yaml
[adr]: ../decisions/016-local-integration-tests-in-tests-directory.md
