# Upgrade analyst: home-ops runtime checks

Some upgrade risks depend on cluster state that git does not hold. Check them with the read-only
commands below before reporting them open. Run a command's `--help` for its syntax. Permissions in
`.opencode/opencode.jsonc` allow only these runtime commands; exec, Secret reads, and mutations are
denied.

- Workloads, Flux, storage, and metrics: a `./scripts/hops.sh` command when one matches (run
  `./scripts/hops.sh --help` once); otherwise `kubectl get`, `describe`, `logs`, `events`, or `top`.
- Helm values in effect: `./scripts/hops.sh flux values` and `./scripts/hops.sh flux defaults`.
- Startup time, restarts, and probe failures: `./scripts/hops.sh app pod`.
- CPU features, such as a required x86-64 microarchitecture level: node-feature-discovery labels
  (`feature.node.kubernetes.io/cpu-*`) from `kubectl get node`.
- Home Assistant integrations and repairs: `./scripts/hass.sh integration list`, `info`, and
  `repairs list`.
- qBittorrent preferences and qui settings: `./scripts/qui.py instances`, then `instance-prefs`,
  `instance-info`, `automations`, or `cross-seed-settings`.

A setting stored only on a volume or in a database, with no command above to read it, stays open;
name the setting and where it lives.
