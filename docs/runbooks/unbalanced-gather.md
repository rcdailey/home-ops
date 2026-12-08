# Unbalanced gather

The gather job consolidates TV shows, anime, and movies that are split across Nezuko's array disks,
one item at a time, through the [Unbalanced][unbalanced] plugin on Nezuko. This runbook covers the
local test setup and the Unbalanced behavior the job depends on.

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

[unbalanced]: https://github.com/jbrodriguez/unbalance
[adr]: ../decisions/016-local-integration-tests-in-tests-directory.md
