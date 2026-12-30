---
name: arr-queue
description: >-
  Use when reviewing a Sonarr or Radarr activity queue, explaining stuck or blocked imports, or
  using `scripts/arrapi.py`. Triggers on phrases like "check my sonarr queue", "why won't this
  import", or "stuck downloads". Do NOT use for Sonarr or Radarr deployment changes.
---

# Sonarr and Radarr queue review

## Workflow

1. Run `./scripts/arrapi.py queue <instance>`. It is read-only.
2. For each stuck item, compare three things: the release title, the media it was matched to, and
   the file inside the download. The app reports no rejection when it matched the wrong season, so
   an empty rejection list does not prove the match. Releases can also contain a different show than
   their title says.
3. When the match is wrong, look up the correct episode's current file with `arrapi.py get` and
   compare quality and score against that file, not the one `queue` printed.
4. When a wrong match repeats across a series, check the history of its other episodes for an
   earlier wrong import that replaced a good file.
5. Recommend one action per item: import as matched, import to a named episode, or remove. Say
   whether a removal needs a blocklist entry to prevent the same grab.

Get user approval before importing, removing, or deleting anything.

## Inspecting files

The app pods mount the Unraid media share at `/media` and include `/app/bin/ffprobe`. Use
`kubectl exec -n media deploy/<instance>` for read-only checks that the API cannot answer, such as
runtime, audio tracks, or subtitles.
