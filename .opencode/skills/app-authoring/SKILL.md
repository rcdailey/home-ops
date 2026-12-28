---
name: app-authoring
description: >-
  Use when adding, restructuring, or reviewing an application under `kubernetes/apps/`; creating
  Flux Kustomizations, HelmReleases, PVCs, ExternalSecrets, HTTPRoutes, or app-template values; or
  choosing repository patterns for a new workload. Do NOT use for a narrow value change whose
  pattern is already established in the app.
---

# Application authoring

Create applications from current repository examples while preserving the root AGENTS.md invariants.
Do not introduce a pattern from another repository when a local example covers it.

## Choose the example

- Start with `kubernetes/apps/media/tautulli/` for an app-template workload.
- Use `kubernetes/apps/media/plex/` for `configMapGenerator` and `config/` files.
- Use `kubernetes/apps/default/headlamp/` for a single-use external HelmRepository chart.
- Use `kubernetes/apps/default/immich/` for multiple controllers or Intel GPU DRA.

## Create the application

1. Create `kubernetes/apps/{namespace}/{app}/` using the selected example's structure.
2. Add `ks.yaml` with `spec.targetNamespace` and the required dependencies.
3. Add `kustomization.yaml` with every resource listed explicitly.
4. Add `helmrelease.yaml` using the chart pattern selected below.
5. Add `pvc.yaml` only when the workload is stateful.
6. Add `externalsecret.yaml` only when the application needs secrets.
7. Add the app's `ks.yaml` to the namespace `kustomization.yaml`.
8. Validate every changed file with `pre-commit run --files <files>`.

The user adds Infisical values with:

```bash
just infisical add-secret /namespace/app/key "value"
```

Do not run this command unless the user explicitly requests it.

## Flux Kustomization

- Set `spec.targetNamespace`; do not set `metadata.namespace` on app resources.
- Depend on `global-config` when using cluster-secret substitution.
- Depend on `rook-ceph-cluster` when using Ceph storage.
- Depend on `garage-instance` in namespace `storage` when using CNPG S3 backups.
- Set `postBuild.substitute.APP` when using the Kopiur or `nfs-scaler` component.
- Add `dependsOn` only for what this Kustomization needs to apply or first start: an operator or
  CRDs for its custom resources, a substitution Secret, a StorageClass, or a Secret it mounts. Do
  not depend on an app whose API this app only calls at runtime; the workload retries instead.
- Set `wait: true` only when another Kustomization depends on this one; otherwise `wait: false`.
  The Kopiur component's `Restore` stays unready while its PVC exists, so `wait: true` would hang.

## Kustomize

- Do not set `namespace`; the parent supplies it.
- List resources explicitly, including `pvc.yaml` only when it has PVCs the Kopiur component does
  not own.
- Put generated configuration files under `config/`.
- Put partial-manifest patches in `patches/<kind>.yaml`, or `patches/<kind>-<purpose>.yaml` when one
  kind has several, and reference them with `path`. Keep `target` in `kustomization.yaml` and short
  JSON patches (`op:` lists) inline. Omit the `yaml-language-server` directive that AGENTS.md
  otherwise requires; partial manifests fail schema validation.
- Use `disableNameSuffixHash: true` only for cross-resource names such as Helm `valuesFrom` or a
  persistence reference.

## Helm chart source

For app-template, use `chartRef` and set `chartRef.namespace: flux-system`. Do not use
`chart.spec.sourceRef`.

For an external chart, use `chart.spec.sourceRef`. Keep a single-use HelmRepository beside the
application; put a source shared by multiple apps in `apps/flux-system/repos` with namespace
`flux-system`.

Put GitRepository sources for Flux Kustomizations in `apps/flux-system/repos`, which the root
Kustomization applies directly; an app Kustomization cannot deploy the source it needs to build
itself.

## Persistence

- Name PVCs for their persisted purpose, following the selected local example.
- `ceph-block` is RWO and requires `Recreate` plus `advancedMounts`.
- `ceph-filesystem` and NFS are RWX and use `RollingUpdate`.
- Use NFS for media and other large shared files.
- When a workload mounts NFS, add the `nfs-scaler` component so it scales to zero while NFS is
  down. It targets the Deployment named `APP`; omit that controller's `replicas`, which every Helm
  upgrade would reapply over the autoscaler.

For backups, add the `kopiur` component and substitute `APP`. The component creates the backed-up
PVC (named `APP` unless `KOPIUR_PVC` is set); do not also declare it in `pvc.yaml`. Set
`KOPIUR_CAPACITY` (default `5Gi`). The defaults are `ReadWriteOnce`, `ceph-block`, and
`csi-ceph-blockpool`. For CephFS, set `KOPIUR_ACCESSMODES: ReadWriteMany`,
`KOPIUR_STORAGECLASS: ceph-filesystem`, and `KOPIUR_SNAPSHOTCLASS: csi-ceph-filesystem`. Flux only
creates this PVC; to resize it, patch the live PVC and then update `KOPIUR_CAPACITY`.

## Controllers and services

- Name the primary controller after the HelmRelease.
- A single service uses the release name. Multiple services append their service key.
- Give each process its own controller when an app has independent main, worker, or cache processes.
- Map persistence through `advancedMounts` for each controller and container.

## Secrets and configuration

- Use `ExternalSecret` with `external-secrets.io/v1` and path `/namespace/app-name/secret-name`.
- Prefer `envFrom`, then `env.valueFrom`, then HelmRelease `valuesFrom`.
- Use `configMapGenerator`; do not create raw ConfigMap resources.
- Use `postBuild.substituteFrom` only for the centrally managed `cluster-secrets` object.

## Optional patterns

For Intel GPU DRA, follow the Immich machine-learning controller. Include its Flux dependency, node
selector, claim resource, pod resource claim, and container claim as one pattern; do not copy only
part of it. Each claim reserves a whole GPU: use one ResourceClaim when an app's pods can share a
GPU on one node, as Immich does, and a ResourceClaimTemplate when each pod needs its own.
