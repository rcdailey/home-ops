# Home-Ops Directives

## Tier 1: Breaking Rules

These rules prevent immediate cluster failures. Violations cause crashes, data corruption, or GitOps
drift.

### GitOps Mindset

**Persistent desired state MUST flow through git.** Imperative commands are allowed for diagnostics
and bounded operational transitions that declarative controllers cannot safely express. Do not use
commit-and-revert pairs solely to toggle temporary operational state. Verify the durable result
matches Git.

- **NEVER delete resources as a symptom fix** - Deleting jobs, pods, or PVCs treats symptoms, not
  causes. Find the manifest issue and fix it.
- **Immutable controller migrations MAY use orphan replacement** - Put the replacement state in Git,
  verify data-bearing resources will be retained, and delete only the controller. Delete PVCs or PVs
  only for an explicitly user-approved reset of disposable telemetry that contains no application
  state.
- **Orphan cleanup MUST be operational, not declarative** - An exact, non-data-bearing object absent
  from Git and without an active GitOps owner MUST be deleted with the underlying cluster CLI after
  verification through `hops`. NEVER create temporary manifests solely to adopt and prune orphans.
  PVCs, PVs, and namespaces are excluded from this exception.
- **NEVER adjust health probes to fix failures** - Probes detect problems, they don't cause them.
  Investigate WHY the probe fails (resource exhaustion, slow startup, missing deps).

### Troubleshooting Approach

1. **Query**: Gather symptoms directly with `hops` or raw CLIs; MUST NOT delegate cluster
   investigation
2. **History**: `git log -p --follow --invert-grep --author="renovate" -- path/to/file.yaml` for
   recent changes
3. **Analyze**: Read manifests, check CRD specs, verify dependencies
4. **Research**: Subagent for reference repositories and upstream documentation
5. **Fix**: Modify manifests to address root cause
6. **Validate**: `pre-commit run --files <changed-files>`

Recurring issues indicate incomplete root cause analysis.

**Cluster queries:** `hops` (`./scripts/hops.sh --help`) and read-only raw CLIs are peers. Use a
`hops` command when one matches the investigation; otherwise compose kubectl, talosctl, flux, or
`ceph` via `deploy/rook-ceph-tools`. A missing `hops` command MUST NOT block or pause work. Do not
modify `hops` during unrelated work; report repeated multi-command sequences as candidates. MUST NOT
print Secret data or container env values.

The `hops` skill owns the bounded mutation exceptions for ephemeral debug pods and Flux
suspend/resume. Those exceptions do not permit unrelated cluster mutations.

### Public Content

This repository is public. Files, commit messages, branches, and PRs MUST describe infrastructure
only.

- **NEVER name external content sources, or the providers and accounts used with them** - State the
  role instead; put a required configuration value in Infisical.
- **NEVER identify specific media** - No titles, file names, library contents, or viewing activity.
  Use a neutral description such as "a 60 GB file". Only application configuration that cannot work
  without a title may contain one.
- **Tooling and notes that need such details belong in `~/code/home-ops-private`** - Look there when
  a script is missing here. Its `blocked-terms.txt` drives the `private-terms-check` hook; add newly
  discovered terms there, never here.

### Storage, Volumes, and Resource Patterns

- **RWO volumes MUST use strategy: Recreate** - RollingUpdate causes Multi-Attach errors during pod
  transitions (ceph-block is RWO)
- **RWO volumes REQUIRE advancedMounts** - Single-pod exclusive access requires explicit
  controller/container specification
- **Sidecars in Jobs/CronJobs with RWO PVCs MUST be native sidecars** (initContainers with
  restartPolicy: Always) - a regular sidecar outlives the main container, keeps the pod running, and
  holds the volume, so the next run hits Multi-Attach errors
- **NEVER specify metadata.namespace in app resources** - Breaks namespace inheritance from parent
  kustomization.yaml
- **App ks.yaml (Flux Kustomization) uses spec.targetNamespace** - Exception to inheritance rule,
  NOT metadata.namespace
- **NEVER use chart.spec.sourceRef for app-template** - Use chartRef (references OCIRepository).
  Exception: External HelmRepository charts may use chart.spec.sourceRef.
- **HelmRelease `sourceRef.namespace` MUST match the source's literal `metadata.namespace`** -
  Renovate compares the written values, not inherited namespaces, and silently skips the chart on a
  mismatch. Omit both for a source beside the app; set both for a shared source
- **chartRef REQUIRES namespace for cross-namespace OCIRepository references** - App-template
  OCIRepository is in flux-system namespace; all HelmReleases MUST specify namespace: flux-system

### Secrets and Configuration

- **App secrets MUST use ExternalSecret with the Infisical ClusterSecretStore**
- **NEVER use postBuild.substituteFrom for app secrets** - Timing race condition with ExternalSecret
  creation causes failures
- **Discover Infisical secrets with `just infisical list [path] [regex]`** - Prints full key paths
  (the ExternalSecret `remoteRef.key` form), never values; the path scopes the recursive search
- **ONLY use postBuild.substituteFrom for cluster-secrets** - Centrally managed by a
  ClusterExternalSecret
- **NEVER use raw ConfigMap resources** - ALWAYS use configMapGenerator in kustomization.yaml with
  files from config/ subdirectory
- **NEVER read, reference, or document `.local` files** (e.g., `.mise.local.toml`, `.envrc.local`).
  These are unversioned and contain secrets/credentials that MUST NOT appear in agent output,
  commits, or documentation.
- **Tooling secrets are already in your environment** - mise decrypts them; `just secret list`
  prints their names. If they are missing, `scripts/age-key.sh` restores the decryption key from
  rbw. Add or update one only with `just secret add <KEY>`. MUST NOT print decrypted values; check
  presence with `[[ -n ${KEY:-} ]]`.

### Scaling

NFS-dependent apps use the `nfs-scaler` component. It creates an HPA that scales from zero to one
using the external `probe_success` metric. The API server has `HPAScaleToZero` enabled. Unraid
drains these apps before planned array stops through the same metric; changing the metric query or
the VictoriaMetrics routes MUST keep `docs/runbooks/unraid-nfs-drain.md` working.

## Tier 2: Conventions

### Worktrees and branches

MUST NOT use worktrees. Work in the current checkout on `main` unless the user requests otherwise.

### Acceptance

The primary validates changes directly with repository checks. Run an independent acceptance audit
only when the user explicitly requests one.

### Application configuration

- Include the appropriate `# yaml-language-server:` directive in YAML files.
- Use `reloader.stakater.com/auto: "true"`, never targeted reloader annotations.
- Prefer YAML defaults by omission.
- Explain only non-obvious exceptions, limitations, and workarounds in comments.
- Do not use the `cluster-apps-` prefix.
- Use `${SECRET_DOMAIN}` instead of real homelab domains in examples and manifests.
- Use `service.namespace` for internal addresses, without `svc.cluster.local`.
- Use bracket notation for container commands and arguments.
- Use America/Chicago when an application needs a timezone.
- Use `smtp-relay.network:587` without application-specific SMTP credentials.

When removing, renaming, or restructuring an app, search the repository for its name, aliases, and
related identifiers before finalizing the change. This includes Homepage, backups, and bucket names.

Load the `app-authoring` skill for new applications or structural application changes.

### Containers and topology

Prefer semantically versioned, rootless, multi-architecture images from `ghcr.io/home-operations/*`,
then `ghcr.io/onedr0p/*`. Avoid Hotio, s6-overlay, and gosu images. Renovate adds digests. Rolling
tags are acceptable only for trivial init containers.

The scheduler already applies `ScheduleAnyway` topology spreading with hostname skew 1. Do not add
explicit topology spreading or pod anti-affinity unless critical infrastructure requires
`DoNotSchedule`.

### Health probes

- Enable a simple HTTP liveness probe.
- Omit readiness for single-replica services.
- Add readiness for multiple replicas only when it is more comprehensive than liveness.
- Omit startup probes unless initialization is slow.
- Omit probe defaults.
- If readiness must match liveness, share the spec with a YAML anchor and explain why.

### Security and networking

- Hardcode an OIDC client ID as the app name; store only the client secret in Infisical.
- Use HTTPRoute, never Ingress.
- Configure External-DNS on Gateways, not HTTPRoutes.
- Label DNSEndpoints with `external-dns/provider: <provider>`.
- Discuss any new LoadBalancer with the user before creating it.
- Route MCP sidecars at `mcp-{service-subdomain}.${SECRET_DOMAIN}`.
- Use full generated service names in route backend references.
- Use explicit SecurityPolicy headers, never wildcards.
- Do not set timeouts or intervals without a concrete reason.

App-template workloads and locally authored containers use UID and GID 1000, `runAsNonRoot`,
`fsGroup: 1000`, and `fsGroupChangePolicy: OnRootMismatch`. For third-party charts and operators,
preserve the upstream identity and volume-ownership model when forcing UID or GID 1000 would require
a root init container, host filesystem ownership changes, or unsupported chart customization.

Apply chart-supported container hardening: disable privilege escalation, use a read-only root
filesystem, and drop all capabilities. Document workload requirements that prevent a control or
require root. Do not duplicate identity fields at container level unless containers need different
identities.

### Telemetry

- Choose metric ingestion from documented workload support. Send native OTLP directly to the
  gateway; scrape Prometheus endpoints with ServiceMonitor or PodMonitor. Assign one owner per
  metric family; never ingest equivalent metrics through both paths.
- OpenTelemetry environment variables configure existing instrumentation; they do not instrument an
  application or require a Collector sidecar.
- Use auto-instrumentation for owned code with tests. Inject agents into third-party workloads only
  after app-specific runtime and startup validation; never enable agents cluster-wide.
- Keep application-specific log parsing in app-owned OpenTelemetry Collector sidecars. Each sidecar
  consumer MUST mount a Collector trigger ConfigMap per `docs/architecture/observability.md`;
  injected sidecars never update in place.
- Use `observability.home-ops/logs=true` for node collection. It includes every container; do not
  add container exclusions.

### Databases

- Give every application its own database.
- Use CloudNativePG for PostgreSQL and MariaDB Operator for MariaDB.
- CNPG clusters require at least two instances so their PDB does not block node drains.
- Decide CNPG S3 backups case by case; when required, use the `cnpg-backup` component and follow
  `docs/architecture/backup-strategy.md`.
- Each CNPG cluster needs its own GarageS3Bucket to avoid permission races.

### Documentation

- Validate Markdown with `markdownlint-cli2`.
- Use reference-style links, real headings, 100-column wrapping, and required blank lines.

Outline is for household and homelab knowledge that changes independently of code or serves
non-technical readers. Repository `docs/` is for ADRs, investigations, runbooks, and reference
material that evolves with code. Load `outline-cli` for Outline operations.

When documenting an investigation, read `docs/investigations/TEMPLATE.md`, create
`docs/investigations/YYYY-MM-DD-slug.md` (the date it started, so names sort chronologically), move
durable decisions into ADRs, and cross-reference them. Investigations are historical snapshots; do
not update them when later decisions supersede their conclusions.

ADRs live in `docs/decisions/` as `NNN-slug.md` with the next free number, following
`docs/decisions/TEMPLATE.md`. This overrides skill defaults such as `docs/adr/`.

Changes made outside GitOps to network infrastructure (UniFi console or settings, Cloudflare) MUST
get a dated record in `docs/network/` stating the change, its reason, and how to verify or revert
it.

## Reference and operations

This repository is `rcdailey/home-ops`. Current cluster inventory is in
`docs/reference/cluster-inventory.md`.

Check local applications first. Copy an example's patterns, not its incidental values: keep a
non-default setting only when its reason applies to the new app; otherwise omit it and use the
default. When no local pattern covers the requirement, consult these reference repositories before
designing a new pattern:

- onedr0p/home-ops
- bjw-s-labs/home-ops
- buroa/k8s-gitops
- m00nwtchr/homelab-cluster
- dsluo/homelab
- aclerici38/home-ops

A push to `main` is the deployment; Flux applies it. Run `flux reconcile` (it asks the user) only
when Flux will not converge to Git on its own, such as a release stalled after failed remediation;
never to speed up a rollout. Use `hops flux values` and `hops flux defaults` instead of Helm values
commands.

Run standalone script help before use rather than relying on a command catalog in this file. Before
calling an application's API, look for a wrapper in `scripts/`. Without one, call the app's route
hostname with its credentials from the environment. Use `kubectl exec` only when the app has no
route.

Use the `cf` CLI for Cloudflare work, not raw API requests; load the `cloudflare-cli` skill first.

Reach Windows hosts with `scripts/rps.sh`; `rps.sh list` prints host aliases. Never commit alias
names or host details; they live only in Bitwarden.

### Dependency upgrades

Skip upgrade PRs labeled `status/hold`, even when named explicitly: MUST NOT analyze, delegate,
approve, or merge them. They do not count toward a batch limit. List them as skipped with the reason
`hold`. Exception: the CI review workflow reviews every PR it is given.

### Conventional commits

Choose the type by intent. Cluster behavior uses `feat`, `fix`, or `refactor`; developer tooling
uses `chore`; CI uses `ci`; Renovate configuration uses `build`; prose-only documentation uses
`docs`. Use `!` for incompatible API or CRD upgrades, storage migrations, and other breaking
changes.

Use the app name as scope for `kubernetes/**`, script name for `scripts/**`, component name for
`.opencode/**`, and subsystem for `talos/**`. Omit scope for repository-wide changes. For mixed
paths, use the type and scope of the change that provides the behavior.
