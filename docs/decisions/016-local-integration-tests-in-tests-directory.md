# Keep local integration test setups in tests/

- **Status:** Accepted
- **Date:** 2026-12-08
- **Decision:** Each local integration test setup lives in `tests/<name>/` with a `compose.yaml`

## Context and Problem Statement

Some code in this repository acts on systems that cannot be tested safely in place, such as the
gather job that moves data between Nezuko's array disks. Testing it needs a local stand-in for the
external system, run in containers, plus tests that drive it. The repository had no place or layout
for such setups, and anything under `kubernetes/` is read by Flux and by the cluster validation
hooks.

## Considered Options

- **`tests/<name>/` at the repository root** - one directory per setup, holding its `compose.yaml`,
  container build files, fixtures, and the tests that use it
- **Beside the app under `kubernetes/apps/`** - keeps the setup next to the code it tests, but the
  cluster validation hooks treat every YAML file there as a manifest
- **Under `scripts/`** - that directory holds runnable command-line tools, not test setups

## Decision Outcome

Chosen option: **`tests/<name>/` at the repository root**, because it keeps local-only files out of
the paths Flux and the manifest hooks read, and gives every future setup the same shape.

A setup's tests reach the code under test through its normal location (for example, a compose
service mounts the app's `config/` directory), so the tested file and the deployed file are the same
file. Each setup documents how to run it in the runbook of the component it tests.

## Consequences

- Good, because local test setups never reach the cluster or its validation hooks
- Good, because a setup can be run and kept for later changes, not rebuilt each time
- Bad, because the tests live away from the code they test, so a change to that code must remember
  the matching `tests/` directory

## References

- [Unbalanced gather runbook][runbook] - the first setup, `tests/unbalanced-gather/`

[runbook]: ../runbooks/unbalanced-gather.md
