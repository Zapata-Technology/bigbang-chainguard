# Testing

Rendering Big Bang only proves that each value now names a Chainguard image. The packages
also have to **run** on those images, so testing has several layers. Each layer catches
things the one before can't.

```mermaid
flowchart LR
    U[Unit tests<br/>pytest tests/] --> SC[Chart scan<br/>bb-scan.py<br/>sh needs bash, empty defaults]
    SC --> V[Render verify<br/>bb-verify.py<br/>standard + FIPS]
    V --> S[Signatures<br/>bb-signatures.py<br/>cosign: org images +<br/>bigbang-* built here]
    V --> AG[Image age<br/>bb-age.py<br/>rebuilt in 30 days]
    V --> CV[CVE gate<br/>bb-cve.py<br/>new fixable Criticals]
    V --> B[Image builds<br/>builds.yml<br/>smoke test + grype]
    S --> C[Run on kind<br/>compat.yml<br/>one package per job]
    B --> C
    C --> RG[results-gate<br/>recorded standard matrix<br/>for this Big Bang version]
    C -.weekly.-> RK[RKE2, CIS profile<br/>rke2.yml<br/>standard + FIPS in a VM]
    RK --> NV[NeuVector scan<br/>deployed + pinned images]
    NV --> SR[Security report<br/>grype, Trivy, advisories,<br/>KEV, EPSS, cosign]
```

| Layer | Runs | Catches |
|---|---|---|
| **Unit** (`tests/`) | every PR (`ci.yml`) | Tag selection, settings and org files, conversion rules and post-renderer patches, value-path discovery, Iron Bank recipe parsing, the image policy, object-storage credentials, the chart scan's rules, the leftovers report, and every `compat/*.yaml` being well formed |
| **Chart scan** (`bb-scan.py`) | every PR | Shell code run by `sh` that needs bash (Chainguard `-dev` images' `sh` is busybox; UBI's is bash), and empty chart defaults written into an app config. Each finding must be listed in `mapping.yaml` `scan_reviewed` with its fix. |
| **Render verify** (`bb-verify.py`) | every PR, standard and FIPS | An image the overlays don't convert; a non-FIPS image in the FIPS overlay; an org image left on a tag instead of its digest pin. The render applies the HelmReleases' post-renderer patches and pins an image only where kustomize does (`containers` and `initContainers` entries), so an image in a custom resource or an operator flag needs `cr_digests` |
| **Signatures** (`bb-signatures.py`) | every PR | An org image Chainguard didn't sign for your org, a `bigbang-*` image `builds.yml` didn't sign on `main` (the signer is `BUILD_SIGNER`, else this repo), or a tag that doesn't exist. This found `neuvector-manager-fips:5.6`, which had no tags. |
| **Image age** (`bb-age.py`) | every PR | An org image not rebuilt in 30 days: a release line Chainguard stopped maintaining. Vault's kubectl 1.30 (19 Critical CVEs in FIPS) was one. Sooner for a line a newer minor replaced: a warning after 7 days without a rebuild while the newer minor is being rebuilt, a failure after 14 (Alertmanager 0.34.2, below) |
| **CVE gate** (`bb-cve.py --changed-from`) | every PR | An image the change adds with a fixable Critical CVE that the image it replaces (the same repository's tag on main) didn't already have; a carried-over Critical is listed but doesn't fail. Web IDE extension manifests in GitLab (`/srv/gitlab/public/assets/webpack/`, read by grype as handlebars, npm, ...) are not counted. It logs into GHCR to scan the private `bigbang-*` images, and reports an image it can't scan as SCAN FAILED, not as a CVE. The weekly report lists each Critical with its fixed-in version. |
| **Builds** (`builds.yml`) | PRs that touch `builds/`, and merges | A rebuilt image whose tools, versions, user or FIPS default changed; a fixable critical CVE; a cosign without the signing flags `builds.yml` uses (`ci.yml` checks) |
| **Run on kind** (`compat.yml`) | the tests a pull request's change reaches; the smoke set for a digest-only change; a release PR: every test (large ones standard); the full matrix weekly; Big Bang's release branch (`bigbang-preview.yml`, a few tests); or by hand | Anything that only shows up at runtime. A watcher reads every container's log during the test, prints errors as they happen and stops early on a failure that won't recover; an OOM kill fails the test. Each job uploads its logs and the cluster's state |
| **Results gate** (`results-gate.py`) | every pull request and push to `main` (`ci.yml`), separate from `verify` | This `BIGBANG_VERSION` has no standard-mode pass for a described test, or for <!-- required-tests -->`release-upgrade-keycloak`, `release-upgrade-mattermost`, `installer-upgrade-to`, `keycloak-migration`, `mattermost-migration`<!-- /required-tests -->. Large tests and `weekly_and_release: true` tests count only on a pull request that changes `BIGBANG_VERSION` (`--base`: the release PR, which runs them); a `weekly_and_release` test that has never passed is not required yet. `registry1: true` tests and the VM tests' rows (`rke2-*`, `fips-kernel-*`) are outside it. A skip is not a pass. It does not run the matrix |
| **FIPS kernel** (`fips-kernel.yml`) | weekly, PRs that touch it, or by hand | What a kernel in FIPS mode changes for the FIPS overlay, which kind (the runner's Ubuntu kernel) can't show. Records `fips-kernel-<test>` rows in the table below. See below |
| **RKE2, CIS profile** (`rke2.yml`) | weekly and by hand install standard and `--fips` (weekly, and by hand with `-f neuvector_report=true`, it also builds the security report: NeuVector's scan of every deployed and pinned image, checked against grype, Trivy, Chainguard's advisories, KEV and EPSS, with each image's signature and SBOM: `scripts/nv-report.py`, `scripts/security-report.py`, artifacts `nv-report[-fips]` and `security-report`); a pull request that touches it or changes `BIGBANG_VERSION` (the release PR) stays standard. Records `rke2-default` rows in the table below | Big Bang's default packages, installed with `bb-install.py`, on the cluster most sites run: Pod Security Admission enforcing `restricted`, the CIS kubelet and etcd settings, real volumes. kind and k3s have none of these. kind's `--kubelet-insecure-tls` stays in the metrics-server test. See below |

## Running packages on kind

```bash
# Locally, against a kind cluster you created (CI makes one per job):
export CGR_TOKEN=$(chainctl auth token --audience cgr.dev)
python scripts/bb-compat.py compat/loki.yaml [--fips]
```

Each `compat/<test>.yaml` names:

- the packages to enable;
- an optional trial mapping, to test an upgrade before `mapping.yaml` takes it;
- the images the test is about (`expect`);
- optional `setup` commands, `values`, `values_files`, `forbid_log`, and `debug` commands;
- for an upgrade, `upgrade_from`: the mapping to install first, or `release: previous` to
  install the newest release's overlays and Flux first (`previous-bigbang`: the newest
  release of the Big Bang version before; `oldest-supported`: of the Big Bang minor two
  before; or a release tag), and commands to run on it (write data) and after Big Bang is
  upgraded to the test's mapping (see "Release-to-release upgrades" below);
- `weekly_and_release: true` for an expensive test that runs weekly, on its own file's pull
  request and on a release PR, not for every package change;
- `registry1: true` when it pulls from Iron Bank. Without `REGISTRY1_USERNAME` and
  `REGISTRY1_PASSWORD` (repository secrets in CI) such a test prints `RESULT ...: SKIPPED`
  and exits 0: a missing account is not an image failure.

Each test then:

1. starts Flux and installs Big Bang with only those packages enabled;
2. waits until every HelmRelease is Ready, and every pod is Ready with no new restarts;
3. checks the **image policy** on everything running in the test namespaces and
   `flux-system`. Every image must be your org's, from your build registry, or an Iron Bank
   image the mapping keeps; in FIPS mode, `-fips` unless documented otherwise. This catches
   images injected at runtime, which rendering never sees;
4. reports each expected image as `EXERCISED` or `NOT EXERCISED`, so a pass never counts an
   image that didn't run: only a container that is running or exited 0 counts, not one in a
   Pending pod or one still pulling. A test where none of its expected images ran fails;
5. fails if any container was **OOMKilled** during the test, even one whose pod restarted
   and came up (the package doesn't fit its memory limit), and lists every other container
   that exited non-zero (`EXITED:`);
6. watches while it waits. Every 30 seconds it reads every container's log and prints the
   first error-looking line each one logs, as it happens (`LIVE <ns>/<pod> <container>:
   ...`: `rake aborted!`, `panic:`, a traceback, `FATAL`, `out of shared memory`, `x509:`,
   ...). It **stops the test early**, with `PROBLEM: stopped early: ...` naming the cause,
   on a failure that waiting won't fix: an OOM kill, a Job that used up its retries, a
   container stuck on `ImagePullBackOff` or a config error for 5 minutes (not an Iron Bank
   image when the run has no Iron Bank login: GitLab's upgrade check), or one restarted
   6 times (about 10 minutes) with an error line in its log; fewer is normal for apps that
   crash until a dependency is up (Harbor's jobservice restarts 3 times). A broken test
   then ends in minutes, not at its timeout;
7. keeps the evidence. While the test runs, every 30 seconds it saves each container's log,
   and after a restart the log of the run that ended, so a crash-looping pod's output
   survives Flux uninstalling a failed release. At the end it adds events, pod
   descriptions, `kubectl describe nodes` (what each node has allocated) and Flux's view of
   every source and HelmRelease.

### Release-to-release upgrades

Three tests install the newest release (`<Big Bang>-cg.<n>`: its overlays, Flux and, when
it is on another Big Bang, that chart), then upgrade to the change's Flux and overlays the
way a site does, and fail if a pod still runs an image digest the release pinned and the
change replaced:

- `release-upgrade`: Kyverno in Enforce mode, Headlamp and Grafana. Kyverno must keep
  admitting the new images; Grafana must reach its database.
- `release-upgrade-keycloak` and `release-upgrade-mattermost`: **data across the upgrade**.
  Before it, `compat/support/upgrade-data.py <app> seed` writes data through the
  application (Keycloak: a realm, a realm role and a user with a password, with kcadm in
  the pod, on Big Bang's PostgreSQL and its PersistentVolume; Mattermost: a user, a team
  and a post with an attached file, through the REST API, on PostgreSQL and SeaweedFS).
  After it, `verify` reads the data back: the same realm and team (their ids), the user
  logs in with the password set before, the role assignment, the post and its file's
  bytes. A schema migration that fails or loses rows fails the test, not just a pod that
  didn't roll. When the upgrade didn't replace the application's pods (no image or spec
  change for it), `verify` restarts them first, so the data is always read after a
  restart by a pod on the change's spec. Mattermost's starting install takes the release's
  own object-storage overlay.
- `release-upgrade-loki` and `release-upgrade-tempo`: **logs and traces across the
  upgrade**, from the newest release of the previous Big Bang version (so Loki's and
  Tempo's own versions can change). Loki is Big Bang's default (monolithic, its chunks and
  WAL on a PersistentVolume): `seed` pushes a log line with a unique text, and `verify`
  queries the time it was written for it. Tempo runs on SeaweedFS: `seed` sends a span and
  waits until Tempo has written a new block to its bucket, and `verify` reads the trace
  back through Tempo's API. Big Bang's default Tempo keeps traces on an emptyDir, so
  traces there never outlive a restart, upgrade or not; a site that keeps traces puts
  Tempo on object storage, as this test does.

A pull request runs them when it changes their files or `upgrade-data.py`, when the
package's overlay entry changes beyond its digests (a new version: when a migration
happens), and for a new Big Bang; the weekly run runs them all in both modes.

`release-upgrade-oldest` starts further back: from the newest release of the Big Bang minor
two before this tree's (`release: oldest-supported`; on 4.1 that is 3.35, across the major),
with Kyverno, Headlamp and Grafana, as a site that skipped a release or two upgrades. It is
`weekly_and_release: true`: the weekly run and a release PR run it, not every pull request.
The release PR's gate requires it once it has passed once. GitLab's
upgrade isn't tested: its fresh install is already a large test (about 25 minutes on kind,
weekly and on release PRs), and an upgrade with its migrations would roughly double it.

One kind test, as `compat.yml` runs it:

```mermaid
sequenceDiagram
    autonumber
    participant J as compat.yml job
    participant H as bb-compat.py
    participant W as watcher<br/>(PodLogKeeper thread)
    participant K as kind cluster
    participant A as artifact<br/>compat-test-mode

    J->>K: create kind (1 control plane, 3 workers)
    J->>H: run the test (standard or --fips)
    H->>H: bb-convert with the trial mapping
    H->>K: serve the package repos from the plan job's git mirror<br/>(bbmirror.py, port 18418, repo1 for any it lacks)
    H->>K: Flux, setup commands, Big Bang with the test's packages
    H->>W: start
    loop every 30 s while the test waits
        W->>K: pods, Jobs, every container's log<br/>(and the run before a restart)
        W->>W: print the first error line (LIVE)<br/>save logs, note OOM kills and bad exits
        W-->>H: a failure waiting won't fix?<br/>stop early, naming it
    end
    H->>K: report pods, image policy, forbid_log, check commands
    H->>W: finish: events, describe pods and nodes, Flux status
    H-->>J: RESULT PASS or FAIL<br/>(an OOM kill fails it)
    J->>A: upload compat.log + diag/ (pass or fail, 14 days)
```

### Reading a test's logs

Each kind job in CI uploads that evidence as the artifact `compat-<test>-<mode>`, pass or
fail, kept 14 days (on the run's page under Artifacts, or):

```bash
gh run download <run id> -n compat-gitlab-standard -D gitlab-logs
```

| File | What it holds |
|---|---|
| `compat.log` | the test's own output: `RESULT`, `PROBLEM`, `EXITED`, the pod report, `== debug` |
| `diag/exits.txt` | every container that was OOMKilled or exited non-zero, and when it was seen |
| `diag/logs/<namespace>/<pod>.<container>.log` | the container's last log (2000 lines) |
| `diag/logs/<namespace>/<pod>.<container>.previous.log` | the run before its last restart: why it crashed |
| `diag/cluster/<namespace>.txt` | pods, Deployments, Jobs, PVCs, Services, events, `describe pod` |
| `diag/cluster/nodes.txt` | node capacity and allocated requests (Pending pods: `Insufficient cpu`) |
| `diag/cluster/flux.txt` | every Flux source and HelmRelease, and `describe helmrelease -n bigbang` |

Run locally, the same files land in `<out>/diag` (the test prints the path), or in
`$COMPAT_DIAG` when set.

## Results

The table is generated: each mode's cell is the newest recorded result of that test, with
its Big Bang version, date and run. Every compat.yml job records its result (artifact
`compat-result-<test>-<mode>`); the nightly `update.yml` collects those of the runs on main
(the weekly schedule and manual runs) with `scripts/test-results.py update --from-main` and
puts the table in its bot pull request. A test with no newer run keeps its last result. Edit
a test's description in `docs/test-results.json`, then run `python scripts/test-results.py
update`; never edit the table itself (`tests/test_repo_rules.py` checks it). Every test has a `check` that proves the package does its job, not only that its pods are Ready (`tests/test_compat_files.py` requires one). Large tests run weekly, on demand, and standard-only on the release PR and the pull requests that change their package; `weekly_and_release` tests weekly and on the release PR; the rest on every pull request that touches what clusters run. `rke2.yml` and `fips-kernel.yml` record their runs here too (`rke2-default`, `fips-kernel-<test>`), outside the results gate.

<!-- results:start -->
<!-- GENERATED by scripts/test-results.py from docs/test-results.json: edit a test's description there; results come from compat.yml runs. Don't edit this table. -->

| Test | What runs | Standard | FIPS | Notes |
|---|---|---|---|---|
| vault-2 | Vault **2.2.1** (`bigbang-vault`) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Big Bang pins 1.21. A fresh install; vault-upgrade covers existing data. Check: `vault status` initialized and unsealed; a KV v2 secret written and read back |
| release-upgrade | Kyverno (Enforce), Headlamp and Grafana installed from the newest release (`<Big Bang>-cg.<n>`), then upgraded to the change's Flux and overlays. On 4.0 the newest release was `3.35.1-cg.62`, so the test crosses the major: Big Bang 3's keys and ClusterPolicies first, then Big Bang 4's `packages.*` and CEL policies | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | What a site pinned to a release does when it moves to the next one. Check: Kyverno admits the org image and refuses docker.io before and after; Grafana's database ok; no pod still runs an image digest the release pinned and the change replaced |
| release-upgrade-keycloak | Keycloak and Big Bang's PostgreSQL (on a PersistentVolume) installed from the newest release, a realm, realm role and user written with kcadm, then upgraded to the change's Flux and overlays | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Data across a release upgrade (Keycloak's schema migration). Check: after the upgrade, and a restart of Keycloak and PostgreSQL if it didn't replace them, the same realm (its id), the user with its role, and the user logs in with the password set before; plus release-upgrade's stale-digest check |
| release-upgrade-mattermost | Mattermost (operator, PostgreSQL from the org's images, files on SeaweedFS) installed from the newest release, a user, team and post with an attached file written through the REST API, then upgraded | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Data across a release upgrade (Mattermost's database migrations, object storage). Check: after the upgrade, and a server restart if it didn't replace the server, the user logs in, the team and post are there, and the file's bytes come back; database status OK |
| release-upgrade-loki | Big Bang's default Loki (monolithic, on a PersistentVolume) installed from the newest release of the previous Big Bang version, a log line with a unique text pushed through the push API, then upgraded to the change's Flux and overlays | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Logs across a release upgrade. Check: after the upgrade, and a restart of Loki if it didn't replace it, a query over the time it was written returns the same line; plus release-upgrade's stale-digest check |
| release-upgrade-tempo | Tempo on SeaweedFS installed from the newest release of the previous Big Bang version, a span sent to the OTLP receiver and kept until its block is in the bucket, then upgraded to the change's Flux and overlays | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Traces across a release upgrade (the new Tempo reads the blocks the old one wrote). Check: after the upgrade, and a restart of Tempo if it didn't replace it, Tempo's API returns the trace; plus release-upgrade's stale-digest check |
| release-upgrade-oldest (weekly, release PRs) | Kyverno, Headlamp and Grafana installed from the newest release of the Big Bang minor two before this tree's (`release: oldest-supported`, N-2: on 4.1 that is `3.35.1-cg.<n>`), then upgraded to the change's Flux and overlays | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | What a site that skipped a release or two does. Weekly and on release PRs only (`weekly_and_release`); results-gate requires it on a release PR once it has passed once. Check: Headlamp serves its UI and Grafana's database is ok after the upgrade; no pod still runs an image digest the release pinned and the change replaced |
| installer-upgrade-to | `bb-install.py upgrade --to` from the previous Big Bang release's own installer to the newest release, with Tempo on SeaweedFS and a Keycloak realm written before the upgrade | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: the realm, role and user survive and the user logs in; the cluster records the new release; Tempo's stored S3 keys still work |
| keycloak-migration | Keycloak and Big Bang's PostgreSQL installed on the org's previous Keycloak line, a realm, role and user written with kcadm, then upgraded to this tree's Keycloak | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | A real schema migration. Check: Keycloak's version changed, and the realm, the user with its role, and the login survive |
| mattermost-migration | Mattermost (operator, PostgreSQL, files on SeaweedFS) installed on the org's previous major line, a team, post and file written, then upgraded to this tree's Mattermost | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | A real database migration. Check: the server version changed, the user logs in, and the team, post and file bytes are still there |
| vault-upgrade | Iron Bank's Vault 1.21 with a KV secret, upgraded to `bigbang-vault` 2.x; the secret read back | **SKIPPED** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **SKIPPED** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Needs an Iron Bank login (`registry1: true`): **SKIPPED** in CI until the `REGISTRY1_USERNAME` and `REGISTRY1_PASSWORD` secrets exist |
| vault-upgrade-upstream | HashiCorp's own Vault 1.21.4 (`docker.io/hashicorp/vault`, pinned by digest; test only, never deployed to a site) with a KV secret, upgraded to `bigbang-vault` 2.x; the secret read back | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | vault-upgrade without Iron Bank. Upstream's image has no curl for Big Bang's autoInit hook, so the test initialises and unseals the starting Vault itself, in the hook's Secret format. Check: Vault 2.x, unsealed, the secret written on 1.21 returned |
| sonarqube | SonarQube community at the overlays' version with its JMX exporter init container (`bigbang-jmx-exporter`, built and loaded by the test) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Big Bang turns the exporter on only with monitoring; the test turns it on and checks the javaagent serves JVM metrics. Was `sonarqube-26.10` (results before the rename are under that name) |
| alloy | grafana-alloy 1.21, config-reloader 0.94 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | With Loki as the destination. Check: Loki has pod logs and cluster events Alloy shipped |
| argocd | dex 2.46, redis exporter 1.96 (`-iamguarded`) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: `/api/version`; the admin gets a session; the controller writes status on a probe Application |
| grafana | k8s-sidecar 2.14 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: `/api/health` database ok; the dashboard sidecar picks up a labelled ConfigMap; each sidecar's health server answers on its own port, and no pod logs `Address already in use` |
| harbor | redis exporter 1.96 (`-iamguarded`) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: `/api/v2.0/health` lists every component healthy |
| headlamp | headlamp 0.46, `kubectl-dev` wait job | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: serves its UI and `/config`; reaches the API server through its cluster proxy |
| kiali | kiali 2.34, Chainguard sidecars (`istio-init`, `istio-proxy`) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | With Istio and a gateway. Check: `/kiali/api` reports Kiali running with the Istio API (port-forward: STRICT mTLS refuses the API server proxy) |
| kyverno-reporter | policy-reporter 3.11, UI 2.9, plugin 0.7 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | With Kyverno. Check: with Kyverno's policies on, PolicyReports exist, the API lists kyverno and the UI answers |
| loki | Loki 3.7 (monolithic) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: a pushed log line is found by `query_range`. Its memcached-exporter, rollout-operator and rules sidecar images don't run in Big Bang's default Loki (no caches, no distributed mode): the test listed only those, so it tested no image until `loki` was added |
| mimir | memcached-exporter 0.18, rollout-operator 0.41 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: a gauge written through the gateway's OTLP endpoint is read back from PromQL |
| mimir-kafka | Mimir on ingest storage: Kafka on the org's kafka-native (off in Big Bang) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: a gauge written through the gateway's OTLP endpoint goes through Kafka and is read back from PromQL |
| monitoring | blackbox-exporter 0.29, snmp-exporter 0.31, config-reloader 0.94 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | With Headlamp, Big Bang's trigger for the Blackbox exporter: a probe of Headlamp returns `probe_success 1`. The SNMP exporter (switched on by the test) serves metrics with its built-in `if_mib` config; FIPS keeps the standard SNMP image (no `-fips`). Monitoring's k8s-sidecar belongs to kube-prometheus-stack's Grafana, which Big Bang turns off; the grafana and loki tests run it |
| neuvector | controller, enforcer and manager 5.7, scanner 4.330, prometheus-exporter 1.1 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | The exporter (the `monitor` subchart, switched on by the test without the monitoring stack) logs in as a `metrics` reader and serves `nv_` metrics |
| renovate | renovate 44.190 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | A CronJob. Check: one run of it completes on Renovate's `local` platform (no git platform token in CI) |
| kyverno-enforce | `restrict-image-registries` (Big Bang 4: a CEL `ValidatingPolicy`) in Enforce with Headlamp and Grafana | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Proves the overlay's allow list admits them. Check: an org-image Pod is admitted and the same Pod from docker.io refused (server dry-run) |
| object-storage | Tempo 3 on SeaweedFS (`OBJECT_STORAGE=seaweedfs`), no MinIO | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Credentials only for enabled packages. Check: a span sent over OTLP is found by trace ID, and Tempo 3's live-store writes its block to the bucket (`max_block_duration` 30s; Tempo 3 has no `/flush`) |
| keycloak | Keycloak 26.8 with Big Bang's PostgreSQL | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: the master realm's OIDC discovery (under `/auth`) and JWKS; the admin logs in with kcadm in the pod |
| external-secrets | External Secrets Operator 2.12 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: an ExternalSecret on ESO's `fake` provider syncs into a Secret |
| fluentbit | Fluent Bit 5.1 shipping to Loki | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: Loki has the streams Fluent Bit labels |
| gatekeeper | Gatekeeper 3.23 and its kubectl jobs | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: a docker.io Pod refused, an org-image Pod admitted, the audit ran (found the allow-list gap below) |
| metrics-server | metrics-server 0.9 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | kind's kubelet certificates may need `--kubelet-insecure-tls`. Check: `kubectl top nodes` and `top pods` return numbers |
| thanos | Thanos 0.42 with Prometheus, blocks on SeaweedFS | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: Query lists the sidecar and store gateway and answers `up` (found the DNS problem below) |
| velero | Velero 1.18, the AWS plugin and the node agent, backups on SeaweedFS | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: a PVC's data is backed up with file-system backup, its namespace deleted and restored, and the data read back |
| istio-ambient | Istio CNI and ztunnel 1.31 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: traffic between two ambient pods goes through ztunnel over HBONE |
| installer | `bb-install.py` end to end: Tempo on SeaweedFS, Keycloak, chart downloaded from repo1 | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Generated S3 keys and Keycloak password. Then `check` passes on the cluster (render and every-image pull test), refuses the same site file in Big Bang 3's keys, and `upgrade` converts it to a plan that changes nothing |
| installer-tls | Default TLS: cert-manager self-signed CA, `*.bigbang.test` on the public gateway | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | HTTPS through the gateway verified against the CA |
| installer-signatures | `--verify-signatures enforce` (the default): Kyverno policy for Chainguard's signatures and `builds.yml`'s | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Policy Ready, a signed org image and a signed `bigbang-base` admitted, an unsigned tag refused |
| installer-upgrade-signatures | `bb-install.py upgrade --to` from the previous Big Bang release's own installer to the newest release with Kyverno on and signatures enforced: the policy swap every such site runs | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: the ImageValidatingPolicy Ready and the old ClusterPolicy gone, a signed org image and a signed `bigbang-base` admitted, an unsigned tag refused; `bb-fleet.py` reads the cluster as OK |
| installer-gitops | `install --gitops`: Big Bang as a Flux HelmRelease from repo1 git and ConfigMaps | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | The `bigbang` HelmRelease Ready; nothing secret in the directory |
| istio-egress-gateway | Istio egress gateway beside istiod | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: the egress waypoint is Programmed and its Envoy ready with config from istiod (the gateway renders only in ambient mode) |
| mattermost-operator | `bigbang-mattermost-operator` (built and loaded by the test) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Starts, takes its leader lease, watches its CRDs. Check: the operator takes a zero-replica Mattermost to `stable` and creates its Deployment |
| tempo-query | `bigbang-tempo-query` (built and loaded by the test) beside Tempo, the chart's `tempoQuery` turned on | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: a span sent to Tempo over OTLP comes back through tempo-query's Jaeger `SpanReaderPlugin/GetTrace` (one gRPC call by hand, curl over HTTP/2) |
| registry-adapter | Chainguard's `neuvector-registry-adapter`, the chart's `cve.adapter` turned on, beside NeuVector | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: Harbor's `GET /endpoint/api/v1/metadata` with basic auth names NeuVector with the scanner's version, which the adapter has only after reaching the controller over its internal gRPC; wrong credentials get 401 |
| minio-operator | `bigbang-minio-operator` and `bigbang-minio-operator-sidecar` (built and loaded by the test) reconciling a small Tenant the test makes (one server, four volumes) in its own namespace | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: the Tenant's pool is initialized, and its pod's `validate-arguments` init container completed and `sidecar` container runs on the built sidecar image. The MinIO server isn't checked: an org without `minio` (Zapata's, `orgs/`) keeps Iron Bank's, which CI can't pull, and a Big Bang minio package pod that never starts fails the test, so the package stays off |
| mattermost | Mattermost 11.11 (`mattermost`, `mattermost-fips`) run by `bigbang-mattermost-operator`, PostgreSQL on the org's image, files on SeaweedFS | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | No bundled PostgreSQL or MinIO; `/api/v4/system/ping` answers OK. The test lowers the server's 2-CPU request to fit kind |
| gitlab (large) | GitLab (webservice, sidekiq, Gitaly, Shell, registry, KAS, toolbox) with PostgreSQL and Redis on the org images (its chart needs external ones since v10), objects on SeaweedFS | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | GitLab chart 10.5.1 on Big Bang 4.0.0; it passed on 3.35.1 since 2026-11-01. It needed the sizing values under `upstream:`, PostgreSQL's `max_locks_per_transaction` at 256, a 40-minute Deployment progress deadline and 15 minutes before the liveness probe restarts Rails: see the findings below and the README's GitLab notes. Check: `/-/readiness?all=1` ok with the database and Gitaly checks; the sign-in page renders |
| gitlab-runner (large) | GitLab Runner registered with that GitLab, with Kyverno (which hands the runner its token) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Passed on 3.35.1 since 2026-11-02 too. The runner registers, loads its config from `/home/gitlab-runner/.gitlab-runner` and stays up (0 restarts). The test checks the registration log and forbids any `PANIC:`; it leaves out GitLab's registry, KAS and exporter, which the runner doesn't use |
| authservice | Authservice 1.1.8 with Istio and its Redis | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Redis is enabled for the test, and the test sets a chain because Big Bang's wrapper emits none. Check: the Redis master stores a key and returns it; authservice accepts a connection on TCP 10003, the chart liveness port |
| eck-operator | ECK operator 3.5 reconciling one Elasticsearch node on the org image (the elasticsearchKibana tag, mmap off) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: the Elasticsearch phase becomes Ready |
| eck-kibana | Big Bang's elasticsearchKibana on the ECK operator: one master and one data node, one Kibana, prometheus-elasticsearch-exporter (mmap off, small heaps) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Check: Kibana's status API says available; the exporter counts both nodes. The test points the exporter at the cluster's HTTPS service (Big Bang leaves it on localhost). FIPS mode runs no Kibana: kibana-fips needs `xpack.security.fipsMode.enabled`, which Kibana allows only on a Platinum or Enterprise license (What the runtime tests found) |
| fortify | Fortify's MySQL (Bitnami chart, org mysql) with the mysqld-exporter sidecar; SSC scaled to zero and the keystore Job off | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Fortify SSC is licensed and on Iron Bank, so only its supporting images run. Check: the exporter reports mysql_up 1 |
| anchore-enterprise | Anchore Enterprise's UI Redis (redis-bb, org redis) with the redis-exporter sidecar; every Anchore Deployment scaled to zero, the upgrade Job off | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | **PASS** on 4.2.0, 2026-12-20 ([run 50589412136](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50589412136)) | Anchore Enterprise is licensed, on Iron Bank and needs an external PostgreSQL, so only its supporting images run. Check: the exporter reports redis_up 1 |
| rke2-default | Big Bang's default packages installed with `bb-install.py` on RKE2's CIS profile (PSA `restricted`) in a KVM VM (`rke2.yml`) | **PASS** on 4.2.0, 2026-12-20 ([run 50617151410](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50617151410)) | **PASS** on 4.2.0, 2026-12-20 ([run 50617151410](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50617151410)) | Weekly, on release PRs and on its own files; not in results-gate. Pull requests standard only. Check: `cluster-check.py` (every HelmRelease and pod Ready, no restarts, no admission refusals) and the CIS profile held |
| fips-kernel-kyverno-enforce | `compat/kyverno-enforce.yaml` with the FIPS overlay on k3s in an AlmaLinux 9 VM with a FIPS-mode kernel (`fips-kernel.yml`) | no run recorded | **PASS** on 4.2.0, 2026-12-20 ([run 50605160643](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50605160643)) | Weekly; FIPS only; not in results-gate. Check: the test's own checks, and `fips_enabled=1` before and after |
| fips-kernel-grafana | `compat/grafana.yaml` with the FIPS overlay on k3s in an AlmaLinux 9 VM with a FIPS-mode kernel (`fips-kernel.yml`) | no run recorded | **PASS** on 4.2.0, 2026-12-20 ([run 50605160643](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50605160643)) | Weekly; FIPS only; not in results-gate. Check: the test's own checks, and `fips_enabled=1` before and after |
| fips-kernel-keycloak | `compat/keycloak.yaml` with the FIPS overlay on k3s in an AlmaLinux 9 VM with a FIPS-mode kernel (`fips-kernel.yml`) | no run recorded | **PASS** on 4.2.0, 2026-12-20 ([run 50605160643](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/50605160643)) | Weekly; FIPS only; not in results-gate. Check: the test's own checks, and `fips_enabled=1` before and after |
| sonarqube-26.10 | - | **PASS** on 4.1.1, 2026-11-20 ([run 44751127538](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/44751127538)) | **PASS** on 4.1.1, 2026-11-20 ([run 44751127538](https://github.com/Zapata-Technology/bigbang-chainguard/actions/runs/44751127538)) | - |
<!-- results:end -->

## What the runtime tests found

None of these showed up when rendering. Most are in the overlays. These are not a chart
value, or they are not in the committed overlays yet:

- GitLab's PostgreSQL `max_locks_per_transaction` 256 is the site database. The installer
  notes it when GitLab is enabled. The kind test sets it in `compat/support/app-deps.py`.
- GitLab's liveness `failureThreshold` 15 is `overrides.gitlab` in `mapping.yaml`. The
  Deployment `progressDeadlineSeconds` 2400 is `progress_deadline`. Both reach the overlay
  the next time `bb-convert.py` runs online. They are not in the committed overlays until that run.
- metrics-server `--kubelet-insecure-tls` stays in `compat/metrics-server.yaml` only.
- The reference org's `neuvector-manager-fips` repository has no tags, so its file in `orgs/`
  keeps the standard manager (`fips: null`). A Ready manager pod on the FIPS overlay is
  still that standard image.
- Kibana on the FIPS overlay needs an Elastic Platinum or Enterprise license (or a 30-day
  trial). The org's `kibana-fips` runs Node.js with FIPS on. Kibana then exits unless
  `xpack.security.fipsMode.enabled: true` ("Configuration mismatch error. xpack.security.fipsMode.enabled
  is set to false and the configured Node.js environment has FIPS enabled", compat/eck-kibana.yaml
  on PR #281). With that setting on, Kibana refuses to start on ECK's default basic license:
  its security plugin allows FIPS mode only from Platinum up ([Kibana FIPS docs](https://www.elastic.co/docs/deploy-manage/security/fips-kib),
  [`fips_service.ts`](https://github.com/elastic/kibana/blob/f47918ff42f69287e5569d3be3a8bc852f737715/x-pack/platform/plugins/shared/security/server/fips/fips_service.ts),
  [`license_service.ts`](https://github.com/elastic/kibana/blob/f47918ff42f69287e5569d3be3a8bc852f737715/x-pack/platform/plugins/shared/security/common/licensing/license_service.ts)
  `allowFips: isLicensePlatinumOrBetter`). So the overlays don't set it. A FIPS site that runs Kibana adds
  the license and `packages.elasticsearchKibana.values.kibana.config` `xpack.security.fipsMode.enabled: true`.
  The kind test runs Kibana in standard mode only; in FIPS mode it runs Elasticsearch and the
  exporter.

| Found by | Problem | Fix |
|---|---|---|
| Every test (Flux) | Chainguard's Flux controllers are a minor ahead of Big Bang's Flux CRDs | `flux/` installs the Flux release the controllers belong to |
| rke2 (Flux) | Pod Security Admission `restricted` (RKE2's CIS profile) refused every Flux controller: Big Bang's `base/flux` patch replaces the container `securityContext`, dropping Flux's own `seccompProfile` | `flux/` and `flux-fips/` end with a patch giving each controller pod `RuntimeDefault` (`fluxrelease.seccomp_patch`) |
| rke2 (kyverno-policies) | PSA refused Big Bang's gluon wait job (no seccomp profile unless `waitJob.seccompProfile` is set), so the post-install hook timed out and every package behind Kyverno's policies waited | `template_defaults` `beside` sets `waitJob.seccompProfile: RuntimeDefault` for every package with a wait job; Istio's gateway chart's schema refuses that key, so it gets the same as a post-renderer patch |
| rke2 (Istio gateways) | Istio's gateway chart gives its pods no seccomp profile; PSA `restricted` refused both gateways | `overrides` for both gateway releases set `upstream.securityContext` with `RuntimeDefault` (keeping the chart's default sysctl) |
| rke2 (installer, signatures) | Big Bang's network policies let Kyverno's admission controller reach only the API server and registry1. With a CNI that enforces them (RKE2's Canal; kind's tests turn the policies off) every signature check timed out fetching Sigstore's trust root, and the enforced policy refused every Pod (istiod, ztunnel, cert-manager's startupapicheck) | With signature checks on, `bb-install.py install` adds a Kyverno egress rule: the admission controller to port 443 anywhere (Sigstore and the registry sit behind CDNs) |
| rke2 (installer) | `bb-install.py status` judged every pod in `kube-system` (Istio's CNI agent goes there) and called RKE2's own CoreDNS, Canal and etcd images "not from the conversion" | `status` judges only the pods of Big Bang's releases in `kube-system` (workloads Flux labelled) |
| installer-signatures (Kyverno 1.20) | Big Bang 4.2.0's Kyverno 1.20 accepts the signature `ClusterPolicy` earlier installers wrote but marks it not Ready and enforces nothing: unsigned images ran with no error anywhere | The installer writes an `ImageValidatingPolicy`, and `install` and `upgrade` delete the old `ClusterPolicy` (#373); `status` and `bb-fleet.py` report a policy that isn't Ready; `installer-upgrade-signatures` runs that upgrade |
| installer-upgrade-to (SeaweedFS) | An install or upgrade that moved SeaweedFS's digest failed: the bucket Job's pod template is immutable (`field is immutable`) | `bb-install.py` deletes the finished Job before applying (#211) |
| installer-upgrade-to (SeaweedFS) | The re-created bucket Job then failed on every retry: `weed shell` exits non-zero on a bucket that exists, under `set -e` | The Job creates only the missing buckets (#213) |
| installer-upgrade-to (installer) | A failed upgrade left the new release recorded in the `bb-install` Secret while the old one ran | The release is recorded only once the install succeeded (#214) |
| keycloak-migration (upgrades) | After `helm upgrade` of Big Bang, a package whose new image reaches it only through its values Secret kept its HelmRelease generation: Ready described the old pods, and Flux applied the new values only at its next interval, after the checks (and after `bb-install.py upgrade` reported done) | `bbcluster.reconcile_helmreleases` asks Flux to reconcile every HelmRelease and waits until it has; the harness and `bb-install.py` call it after the upgrade (#215) |
| vault-2 | Big Bang's post-start hook needs `curl`, which Chainguard's vault doesn't have | `bigbang-vault` adds it |
| headlamp, alloy | Big Bang's jobs run `/bin/bash`, which Chainguard's `kubectl` doesn't have | `kubectl(-fips)-dev` |
| kiali | `istio-init` was built from `hub` + `proxy_init.image`, so it still pulled Iron Bank's | Overrides set `hub`, `tag` and `proxy_init.image` |
| kiali | The gateway wait job compares proxy tags with istiod's version label, which the chart sets to Big Bang's patch | A Flux post-renderer sets the label to the deployed patch |
| argocd, harbor | Bitnami's Redis chart starts the exporter with `/bin/bash -ec redis_exporter` | `prometheus-redis-exporter-iamguarded` |
| fortify | Bitnami's MySQL chart starts mysqld-exporter with `/bin/bash -ec` too | `prometheus-mysqld-exporter-iamguarded` |
| fortify | Big Bang's MySQL args `[mysqld, --defaults-file=...]` assume Iron Bank's entrypoint; Chainguard's `mysql` entrypoint already ends in `mysqld`, so mysqld refused `--defaults-file` and the datadir was never initialised. `mysql-iamguarded` doesn't fit either: its layout is `/opt/iamguarded`, not the `/bitnami` paths the chart mounts | `overrides.fortify` sets the args to `[--defaults-file=...]` on the plain `mysql` |
| fortify | Big Bang's my.cnf names Iron Bank's paths: `plugin_dir=/usr/lib64/mysql/plugin` (mysqld couldn't load `component_reference_cache`) and `socket=/var/run/mysqld/mysqld.sock`, which in Chainguard's image is the built-in `/run/mysqld/mysqld.sock` through the `/var/run` link, so `docker-entrypoint.sh` linked the temporary server's socket to itself and first-time init exited 1. mysqld's log went to `stderr.err` in the datadir, not the pod log | `overrides.fortify` adds `--plugin-dir=/usr/lib/mysql-8.4/plugin` and `--socket=/run/mysqld/mysqld.sock` |
| rke2 (neuvector) | Chainguard's `neuvector-scanner` has a `/tmp` owned by 65532 at mode 755; on RKE2 the scanner couldn't create `/tmp/neuvector`, never registered with the controller, and NeuVector scanned nothing while every pod was Ready (kind, running it as root with every capability, didn't show it) | `overrides.neuvector` mounts an emptyDir at the scanner's `/tmp` |
| rke2 (NeuVector report) | Prometheus, Alertmanager, Thanos, both config-reloaders, Alloy, cert-manager's ACME solver, Elasticsearch, Kibana, Mattermost, Kiali and Istio's sidecars ran on tags: they are set in custom resources, operator flags or istiod's ConfigMap, where the post-renderer's kustomize digest pins never reach, and `bb-verify` counted them as pinned. A Chainguard rebuild reached clusters without a pull request | `cr_digests` in `mapping.yaml` pins each through the chart's own digest value or a patch on the resource; `bb-images.py` pins only what kustomize reaches and applies the patches |
| rke2 (NeuVector report) | Alertmanager 0.34.2 (Iron Bank's line) had glibc CVE-2026-84243 (High), the one High grype confirmed in both modes: Chainguard stopped rebuilding 0.34 when 0.35 came out, 13 days earlier, and `bb-age.py`'s 30 days hadn't passed | `min_version: "0.35"`; `bb-age.py` flags a line a newer minor replaced after 7 days and fails after 14 |
| rke2 (NeuVector report) | NeuVector's own images, which it scans by reference (registry scan), all failed "Image not found" after 60 s each, retried or not (run 45224818136): Big Bang's default NetworkPolicies let the scanner reach only the Kubernetes API, so it can't pull from any registry. The kubelet pulls from the node, outside the policies, so the pods ran | `rke2.yml` applies a NetworkPolicy for the report only (scanner and controller to 443). A site that wants NeuVector's registry scans adds that egress itself ([Troubleshooting](troubleshooting.md#neuvectors-registry-scans-fail-image-not-found)) |
| fortify (FIPS) | Without TLS, MySQL 8.4's `caching_sha2_password` sends the password with RSA-OAEP SHA-1, which the FIPS mysqld-exporter (Go FIPS 140 mode) refuses, so `mysql_up` stayed 0 | `overrides.fortify` gives the exporter `--tls.insecure-skip-verify` (TLS over the pod's loopback; mysqld's certificate is self-generated) |
| sonarqube | Its JMX init container needs Iron Bank's `/opt/jmx_exporter` jar, `sh` and `curl`, which Chainguard's `jmx-exporter-iamguarded` lacks | `bigbang-jmx-exporter`: the jar at Iron Bank's version on `busybox(-fips)-dev` |
| release-upgrade | Big Bang 4's Grafana chart (14.2.0) gives the dashboards and datasources sidecars the same health port (k8s-sidecar 2.14's default 8080); the second logs `OSError: [Errno 98] Address already in use` and runs without a health server. Upstream: Iron Bank's image is the same 2.14.1 | `overrides.grafana` sets `HEALTH_PORT` 8084 and 8082, the chart's own ports |
| kyverno-enforce | Kyverno policies' wait script is `#!/bin/sh` with bash arrays; busybox `sh` fails on it | `bash_wait_jobs`: a post-renderer runs it with bash |
| kyverno-enforce | Big Bang's non-root policies render `preconditions.all: null` with no excluded containers | The test excludes a placeholder container (Istio normally supplies the list) |
| object-storage | Tempo 2.10.10 refuses the chart's empty `opencensus` receiver, which Flux's render keeps even when our values set it to null | `overrides.tempo` replaces the chart's config template with a copy that omits it |
| object-storage | Big Bang creates Mimir's credential Secret even with Mimir off | Site file sets credentials only for enabled packages |
| mattermost | The Mattermost Operator sets `MM_FILESETTINGS_AMAZONS3SSL=true` for every external file store (false only for a MinIO it manages), so Mattermost would speak HTTPS to an `http://` SeaweedFS endpoint. SeaweedFS also needs path-style requests | Big Bang 4.1.0's Mattermost template writes those env vars from `objectStorage.disableSSL` and `objectStorage.forcePathStyle`. `object-storage.yaml` sets `disableSSL` from the endpoint scheme and `forcePathStyle: true`. The generated overlay picks that up on the next online `bb-convert.py` |
| velero | The chart's placeholder snapshot location has an empty credential that Flux keeps; Velero's CRD rejects it | No snapshot locations with S3 object storage |
| thanos | Monitoring depends on the `prometheusOperatorCRDs` package, which also creates the `monitoring` namespace | Keep it on (the installer's preflight checks) |
| keycloak (FIPS) | Big Bang's default admin (`password`) and database (`keycloak`) passwords are too short for FIPS ("password must be at least 112 bits") | Test passwords; the installer generates both on a fresh Keycloak |
| every PR (block mode) | cgr.dev serves layers and signatures from Cloudflare R2 | harden-runner allows `*.r2.cloudflarestorage.com` |
| keycloak | A Chainguard rebuild of 26.8.1 made `quarkus-application.dat` 0770 65532/65532; Big Bang's uid 1000 couldn't read it | `overrides.keycloak` runs as the image's user; digest pins stop a rebuild arriving untested |
| gitlab | Its chart sets `GODEBUG=tlskyber=0`, which newer Go refuses: Gitaly, Shell and the registry died at start | `overrides.gitlab` sets `tlsmlkem=0` |
| gitlab | Its migrations load the whole schema in one transaction; PostgreSQL's default `max_locks_per_transaction` (64) fails it with `out of shared memory`, so GitLab never starts | The test's PostgreSQL runs with 256. The installer notes the same when GitLab is enabled. **A site's external PostgreSQL for GitLab needs it raised too.** The chart does not configure that server |
| gitlab | On a 2-CPU runner the migrations take about 10 minutes; webservice and sidekiq wait on them past Kubernetes' 10-minute `progressDeadlineSeconds`, the Deployment turns Failed and Helm stops the install (`failed early due to stalled resources`) | `mapping.yaml` `progress_deadline` is 2400 for `packages.gitlab` (a post-renderer patch beside the digest pins). It reaches the overlay on the next online `bb-convert.py`. The kind test still patches the same field (`compat/support/progress-deadline.py`); JSON Patch `add` replaces an existing value |
| gitlab | Webservice and Sidekiq (Rails) take more than the liveness probe's ~3 minutes (20 s, then 3 failures 60 s apart) to boot on a 2-CPU runner in FIPS mode; the probe killed them mid-boot until the test timed out | `overrides.gitlab` sets `failureThreshold` 15 (~15 minutes) on webservice and sidekiq. It reaches the overlay on the next online `bb-convert.py` |
| gatekeeper | Big Bang's `allowed-docker-registries` constraint (deny) admits only Iron Bank's registries: with Gatekeeper on, every org image was refused ("invalid repository for image") | `bb-convert.py` writes Gatekeeper's allow list like Kyverno's (`registry_policies`): Iron Bank's registries, the org, `BUILD_REGISTRY` and every `ref` owner |
| thanos | Thanos Query had no stores: its default DNS resolver (miekgdns) tries the search domains first and stops at the first empty answer, and CI's Azure runners add one (AKS nodes do too). Pods were Ready the whole time. Not image-specific | `overrides.thanos` sets `--store.sd-dns-resolver=golang` (ships to deployments) |
| istio-egress-gateway | The test passed with its gateway never deployed ("0 of 1 expected images ran"): Big Bang renders `istioEgressGateway` only in ambient mode | The test enables `istioCNI` and `ztunnel`; `bb-compat.py` now fails a test where none of the expected images ran |
| gitlab-runner | In FIPS mode, with Kyverno and the runner beside GitLab, webservice was OOMKilled after 36 minutes under its 3G limit while its node was under MemoryPressure; the same webservice passes in `gitlab.yaml`. Most likely the 7 GB runner running out, not a limit too low | The runner test leaves out the container registry, KAS and the metrics exporter, which the runner doesn't use |
| gitlab-runner | Once it had a token, the runner registered and then crashed: `PANIC: creating directory: mkdir /.gitlab-runner: permission denied`. The chart mounts its writable config at `/home/gitlab-runner/.gitlab-runner`, Iron Bank's user's home; the Chainguard image's user has another home. Restarted, it registered again and GitLab rate-limited it | `overrides.gitlab-runner` sets `HOME=/home/gitlab-runner`; the test forbids any runner `PANIC:` |
| gitlab-runner | The test passed while the runner logged `PANIC: The registration-token needs to be entered`: its pod stays Ready without registering. Big Bang copies GitLab's runner token with a Kyverno policy (`autoRegister` needs Kyverno), and the test had Kyverno off | The test enables Kyverno, forbids that log line and checks the runner logs a successful registration. Sites: keep Kyverno on with GitLab Runner, or give the runner a token yourself |
| gitlab | Chart v10 has no bundled PostgreSQL or Redis | `compat/support/app-deps.py` deploys them from the org's images |
| mattermost (signatures) | Digest pins rendered as `name:@sha256` for an image with no tag | `kustomize_image` renders `name@digest` |
| cve-report | Vault's kubectl 1.30 pin resolved to the org's unmaintained 1.30 FIPS image (19 Critical) | `min_version: "1.34"` on kubectl |
| signatures (CI) | `builds.yml` pushed the release tag about a minute before signing it; a check in that window found the tag unsigned, and an enforcing cluster would refuse the Pod | Push `<tag>-staging`, sign its digest, then move `<tag>` |
| neuvector | The `monitor` subchart builds the exporter's image from its own `monitor.registry`, not `exporter.image.registry`; the conversion blanked it, so the image rendered as `/neuvector-prometheus-exporter:<tag>` (rendering missed it: the subchart installs only with monitoring) | `overrides.neuvector` sets `monitor.registry` to the org |
| monitoring | The SNMP exporter chart reads its pull secrets from top-level `imagePullSecrets`; Big Bang sets `snmpExporter.image.imagePullSecrets`, which nothing reads, so the pod pulled the org's image anonymously and never started (Iron Bank's would fail the same way) | `overrides.monitoring` sets `snmpExporter.imagePullSecrets` |
| cve-report | `devops-tester`'s chainsaw carried old grpc, x/net and go-jose (4 fixable Highs) | `chainsaw.go_bumps` in `builds/devops-tester/recipe.yaml` raises them |

The two shell problems led to `bb-scan.py`, which found the same pattern in Alloy's upgrade
job (fixed by `bigbang-base` linking `sh` to bash, as UBI does) and Fortify's keystore job
(`bash_commands`).

## The FIPS overlay on a FIPS kernel

kind's nodes share the runner's kernel, and GitHub's Ubuntu kernel is not in FIPS mode, so
the kind tests run the FIPS images on a kernel that reports `fips_enabled = 0`. A STIG'd RHEL
node or an AKS FIPS node pool reports 1, and some FIPS modules (Keycloak's BC-FIPS, OpenSSL's
FIPS provider) look at it. `fips-kernel.yml` covers that gap:

1. checks the runner has `/dev/kvm` (without it a VM would be emulated, far too slow);
2. boots AlmaLinux 9 GenericCloud (pinned build and checksum) under QEMU/KVM, runs
   `fips-mode-setup --enable` and reboots: RHEL's documented way to put an installed system
   in FIPS mode (`fips=1` on the kernel command line, the FIPS crypto policy);
3. fails unless `/proc/sys/crypto/fips_enabled` is 1, then installs k3s (pinned, by checksum)
   and forwards its API to the runner (`.github/fips-vm.sh`);
4. runs `bb-compat.py compat/<test>.yaml --fips` against it for a few small tests
   (`kyverno-enforce`, `grafana`, `keycloak`), one VM per job;
5. checks `fips_enabled` again after the test, so a pass always means a FIPS kernel.

It runs weekly, on pull requests that change it, and by hand from main
(`gh workflow run fips-kernel.yml --ref main`). Each job records its result as
`fips-kernel-<test>` (FIPS mode; artifact `compat-result-fips-kernel-<test>-fips`) for the
results table, outside `results-gate`. The artifact `fips-kernel-<test>` holds the
usual `compat.log` and `diag/`, plus the VM's kernel log, k3s log and serial console. SELinux
is permissive in the VM (k3s's SELinux policy is another package repository); the VM gets
4 vCPUs on the runner's 2 CPUs (Kubernetes schedules by requests; kind's four nodes share
the CPUs the same way) and 5.5 GB of its 7 GB.

**Results (2026-11-02, run 41527896079):** `kyverno-enforce`, `grafana` and `keycloak` pass
with the FIPS overlay, `fips_enabled=1` and the FIPS crypto policy before and after each
test. Keycloak's BC-FIPS started, served its realm and took the admin's login on the FIPS
kernel. Nothing in the images broke; what a FIPS kernel did break was the test's own tooling:

- sshd refuses Ed25519 keys under RHEL 9's FIPS policy, so the VM was unreachable after the
  FIPS reboot until the runner's key became ECDSA P-384. A site's automation that logs into
  FIPS nodes with Ed25519 keys fails the same way.
- RHEL's `sudo` resets `PATH` to `secure_path`, without `/usr/local/bin` (where k3s installs):
  call it by full path.

One more thing to watch: in 1 of 4 kyverno-enforce runs on the FIPS kernel (run
41529934922, passed on re-run), Kyverno's reports controller was OOMKilled at Big Bang's
128Mi limit while the node had 2.4 GB free: its own cgroup ran out (about 110 MB anonymous
plus 105 MB file pages), not the node. It has never happened on kind. On Big Bang 4 it
recurred in 2 of 3 FIPS runs of `compat/release-upgrade.yaml`, right after the upgrade from
3.35.1, when Kyverno rebuilds every report for the new CEL policies. The overlays now set
that limit to 256Mi (`overrides.kyverno` in mapping.yaml). A site that still sees the reports
controller restart can raise
`packages.kyverno.values.upstream.reportsController.resources.limits.memory` further.

## Big Bang on RKE2 with the CIS profile

Most Big Bang sites run RKE2 hardened to CIS. That cluster refuses what kind and k3s allow:
Pod Security Admission (PSA) enforces `restricted` in every namespace not exempted, the
kubelet refuses to start on unsafe kernel settings, etcd runs as its own user, and volumes
come from a real StorageClass. A package that needs a privilege PSA refuses passes every kind
test and fails at a site. `rke2.yml` covers that gap, the way a site installs:

1. boots AlmaLinux 9 under QEMU/KVM, as the FIPS test does (`.github/vm-lib.sh`, shared by
   both VMs), with twice the runner's CPUs (at least 8) and all but 2 GB of its memory. It runs
   on the runner the repository variable `RKE2_RUNNER` names, else `ubuntu-latest`; on a
   runner under 14 GB the VM gets 12 GB backed by swap (see the results below);
2. installs RKE2 `v1.35.10+rke2r1` (Kubernetes 1.35, the minor kind and the FIPS VM run) from
   its release: the release's checksum file is pinned by SHA256 and vouches for the tarball
   and the airgap images (core and Canal, so nothing of RKE2's comes from Docker Hub);
   `install.sh` from the same tag, also by SHA256 (`.github/rke2-vm.sh`);
3. configures `profile: cis` with what RKE2's CIS guide requires (the `etcd` user,
   `rke2-cis-sysctl.conf`), RKE2's own CIS PSA configuration (`restricted`, enforced) with
   the exemptions listed below, and local-path-provisioner (manifest by SHA256, images by
   digest; the provisioner is the org's Chainguard image, pulled with its own namespace's
   secret) as the default StorageClass; RKE2's ingress-nginx is off (Big Bang brings Istio's
   gateway), its metrics-server stays, as at a site;
4. checks the profile is in effect (etcd runs as `etcd`; PSA refuses a privileged pod in
   `default`) before the install and again after it;
5. writes a site file with Big Bang's defaults (`bb-install.py init`), runs
   `bb-install.py check`, then `bb-install.py install` (`--small-cluster` only lowers
   Flux's requests on the one node). A pull request uses the standard overlay. The weekly
   run and a manual run also install once with `--fips`.
6. `scripts/cluster-check.py`: fails on any HelmRelease that isn't Ready, any pod in any namespace that isn't Ready (or a
   finished Job), any container restart, an image that can't be pulled, and any pod refused
   by PSA or an admission webhook. Events are kept for the whole run (the API server forgets
   them after an hour), since a controller whose pod was refused keeps retrying and the pod
   never shows up as failing.

The PSA exemptions are what a site on RKE2's CIS profile has to configure for Big Bang's
default packages, because their node agents need the host, which `restricted` and `baseline`
forbid: `istio-system` (ztunnel), `neuvector` (the enforcer is privileged), `monitoring`
(node-exporter: host network, PID and filesystem), `alloy` (reads pod logs from the host),
plus RKE2's defaults (`kube-system`, which holds Istio's CNI agent, `cis-operator-system`,
`tigera-operator`) and `local-path-storage`. Every other namespace (Flux, SeaweedFS, Kyverno,
Loki, Tempo, Grafana, Kiali, cert-manager, the gateway) must pass `restricted`.

It runs weekly (Sunday 11:00 UTC), on pull requests that change it or `BIGBANG_VERSION` (the
release PR: a new Big Bang on RKE2 before it merges; not on overlay changes, since a path
filter can't tell a tag change from the nightly digest refresh), and by hand from main
(`gh workflow run rke2.yml --ref main`; from another branch the Chainguard login fails, as
for the kind tests). A scheduled or pull request run stops at once with an error when
`RKE2_RUNNER` is empty: `ubuntu-latest` can't pass it. Each job records its result as
`rke2-default` (artifact `compat-result-rke2-default-<mode>`), which `test-results.py update`
puts in the results table; `results-gate` never requires it. The harden-runner egress policy blocks every host it doesn't list, the
VM's traffic included (it leaves through the runner): Sigstore's hosts are on the list because
Kyverno fetches its trust roots to check each image's signature for the installer's signature
policy; blocked, every Deployment timed out in Kyverno's webhook. The artifacts
`rke2-default-packages` and `rke2-default-packages-fips` hold the `check`, `install` and
`cluster-check` logs, every pod's log, the events, and the VM's RKE2, kubelet, audit and
kernel logs. Not covered: SELinux (permissive in the VM; `rke2-selinux` is another package
repository) and several nodes. The FIPS overlay runs on the weekly and manual jobs, not
on a pull request. kind's `--kubelet-insecure-tls` stays in `compat/metrics-server.yaml`.

**Results (2026-11-04, PR #137, runs 41784393791 to 41812789877):** not passing yet, because
a standard private-repository runner (2 CPUs, 7 GB) can't hold Big Bang's default packages.
RKE2, the CIS profile, PSA and local-path come up in every run (about 9 minutes), and
`bb-install.py check` passes (46 of 46 images pullable). Each run got further as the
findings above were fixed: Flux (seccomp), Kyverno's policies (the wait job's seccomp), the
installer's status (RKE2's own pods), Sigstore through the egress block and through Big
Bang's network policies, Istio's gateways (seccomp). With 6 GB the node ran out of memory
requests before istiod (4.7 GiB requested by RKE2, Flux, Kyverno and SeaweedFS alone). With
12 GB on swap everything scheduled, but the control plane starved: the controller manager
and scheduler lost their leases and Kyverno's webhook timed out, so cert-manager and the
gateways failed to install.

**On the 8-core/32 GB runner (`RKE2_RUNNER=ubuntu-rke2`, 2026-11-05, run 42041496095):** the
control plane held, and 15 of 19 HelmReleases became Ready (34 images, all converted). What
remained:
- PSA `restricted` refused Kiali's operator and Loki (no seccomp profile) and Tempo (no
  seccomp profile, `allowPrivilegeEscalation` unset). `mapping.yaml` `overrides` add them
  (`kiali` also for the Kiali server its operator creates); Alloy waited on Loki.
- NeuVector's enforcer exited 254 ("couldn't initialize inotify: too many open files") at
  AlmaLinux's default of 128 inotify instances per user, and the exporter couldn't log in
  to the controller meanwhile. **A Big Bang node needs `fs.inotify.max_user_instances=8192`
  and `fs.inotify.max_user_watches=524288`**; the VM sets them (`.github/rke2-vm.sh`).

**Second run (run 42047840509):** Kiali and NeuVector came up; 16 of 19 HelmReleases Ready.
- Tempo's S3 calls to the in-cluster SeaweedFS timed out: Canal enforces Big Bang's network
  policies (kind's CNI doesn't), and they allow object storage only at MinIO. The object
  storage overlay now gives each package using SeaweedFS egress to it
  (`objstore.seaweedfs_egress`).
- Loki's volume was never created: Big Bang's Kyverno policies refused local-path's helper
  pod (a host path, an image outside the allowed registries). The test excludes
  `local-path-storage` (`kyvernoPolicies.values.policies.excludeNamespaces`); a site does
  the same for its storage provisioner's namespace.

**Third run (run 42056914565, after one re-run for GitHub's 504s):** Tempo came up; 17 of 19.
- Kyverno's `restrict-host-path-mount-pv` refused local-path's hostPath PersistentVolume for
  Loki (a PV has no namespace, so the exclusion doesn't reach it). The VM's StorageClass now
  makes `local` volumes (`defaultVolumeType: local`). At a site, use storage that doesn't
  make hostPath PVs, or exclude them from that policy.
- NeuVector's exporter restarted 4 times in its first minute, until the controller
  answered, then ran for 20. `cluster-check.py` waits until such a container (Ready, at
  most 5 restarts) has run 10 minutes, then reports its restarts as a note, not a failure.

**Fourth run (run 42066570084):** all 19 HelmReleases Ready on RKE2's CIS profile. The one
problem left was the exporter's startup restarts, judged before it had run 10 minutes:
`cluster-check.py` now waits for that.

### NeuVector's scan of every deployed image

Weekly, and by hand (`gh workflow run rke2.yml --ref main -f neuvector_report=true`), after
the install the job has the NeuVector that Big Bang deploys scan every image the cluster
runs, and every other image the overlays pin (Big Bang's optional packages: GitLab, Vault,
Mattermost and the rest; `security-report.py pins` lists them), by reference at the pinned
digest, three at a time (`--jobs 3`). It uploads the result (artifact `nv-report[-fips]`:
`nv-report.json` and `nv-report.md`, also in the job summary; the optional images are under
"Not deployed"). It is not part of the recorded result.

To rebuild only the report from an earlier run's scans, without the VM:

```bash
gh workflow run rke2.yml --ref main -f report_from_run=<run id>
```

**Published.** The weekly run (or `-f publish_report=true`) attaches the PDF to the latest
release, and opens the bot pull request `bot/security-report` with
[docs/security-report.pdf](security-report.pdf) and [docs/security-report.md](security-report.md)
(the counts) when the counts changed; `automerge.yml` merges it when green. Unchanged counts
open no pull request, so a 2 MB PDF doesn't land in git every week. `release.py` attaches
`docs/security-report.pdf` to each new release and links it in the notes.

Then the `security-report` job (a standard runner) builds the report from both jobs' scans
(`scripts/security-report.py`, artifact `security-report`: `security-report.pdf`,
`report.html`, `images.json`, `cves.json`, `scan.json`):

- **Three scanners.** grype and Trivy scan the same digests from the registry; both read
  Chainguard's security data, NeuVector doesn't. Package names and versions are normalized
  so one finding the scanners spell differently is one row. Trivy is retried (4 tries, 15 s
  apart) when it fails, as it does while another scan holds its cache lock.
- **Chainguard's advisories.** Each finding is matched to the advisory for a package in that
  image (packages.cgr.dev and packages.wolfi.dev security databases): not affected, fixed
  in this build, fixed in a newer build, or none. Advisories are filed under the source
  package, so a subpackage (Trivy's `SrcName`, as in the FIPS Kyverno images) is matched
  through it. A Critical or High counts as open unless the advisory says not affected or
  fixed at or below the installed version.
- **Exploitation.** Each CVE's place on CISA's Known Exploited Vulnerabilities list and its
  EPSS score (FIRST.org).
- **Supply chain.** `cosign verify` (the expected keyless signature) and
  `cosign verify-attestation --type spdxjson` (a signed SBOM) for every org and built image,
  and whether the overlays pin it by digest.
- **The PDF** lists every open Critical; the optional packages' open Highs (several hundred)
  are counted per image and package. `cves.json` and the report page list each one.

```mermaid
flowchart LR
    subgraph vm[rke2.yml, per mode, in the VM]
        PI[security-report.py pins<br/>every image the overlays pin] --> NR[nv-report.py<br/>deployed + not deployed]
    end
    NR --> N[(nv-report.json<br/>standard + FIPS)]
    PR["-f report_from_run=&lt;id&gt;<br/>an earlier run's artifacts"] -.-> N
    subgraph sr[security-report job, standard runner]
        S[security-report.py scan] --> G[grype] & T[Trivy<br/>retried] & C[cosign verify<br/>+ SBOM attestation]
        G & T & C --> B[security-report.py build]
    end
    N --> S
    A[(Chainguard and Wolfi<br/>security databases)] --> B
    K[(CISA KEV, FIRST EPSS)] --> B
    B --> O[(security-report.pdf, report.html<br/>images.json, cves.json, scan.json)]
```

```mermaid
flowchart LR
    I[bb-install.py install<br/>Big Bang's default packages] --> W[NeuVector scans<br/>every running container]
    I --> NP["Test-only NetworkPolicy:<br/>scanner + controller to 443"]
    NP --> R
    W --> P{packages found?}
    P -- yes --> J[nv-report.py]
    P -- "no: its own images,<br/>or none found" --> R["Scan by reference<br/>POST /v1/scan/repository<br/>at the deployed digest"]
    R --> J
    J --> A[(nv-report.json + .md<br/>per image: origin, digest,<br/>counts, each CVE)]
```

- **Login.** `nv-report.py` logs in as `admin` with the chart's bootstrap password and sets a
  random one, as NeuVector requires on first login; neither is printed or saved. The API is
  reached through a port-forward to the controller (Big Bang creates no API Service).
- **NeuVector's own images** are left out of its workload scan, so they, and any image it
  found no packages in, are scanned by reference with the org's pull token. That needs the
  scanner to reach the registry: Big Bang's default NetworkPolicies allow it only the
  Kubernetes API, so each such scan waited 60 s and failed "Image not found" until the step
  added the policy above (run 45224818136; [Troubleshooting](troubleshooting.md#neuvectors-registry-scans-fail-image-not-found)
  has the site's version). A "Image not found" is still retried, for a registry's transient 503.
- **Results (2026-11-24, run 45325627270, NeuVector 5.7.0, CVE database 4.330):** every
  image scanned in both modes. NeuVector reports 1 Critical and 29 High (standard) and 0 and
  29 (FIPS) across 38 Chainguard images, most of them `golang.org/x/net` compiled into Go
  binaries; grype, which reads Chainguard's advisories, reports none of those, and its only
  Highs are 5 in each SeaweedFS image (apache/thrift 0.24.0, no newer Chainguard tag). RKE2's
  own 11 images carried 24 Critical and 151 High on v1.35.9; on v1.35.10+rke2r1 (run
  45336505843, same Chainguard results) 2 Critical and 43 High, the 2 Critical in
  local-path-provisioner (the VM's storage, its newest release); the VM now runs Chainguard's
  local-path-provisioner (grype: Rancher's v0.0.37 2 Critical and 19 High, Chainguard's
  none), which leaves RKE2's own images. NeuVector 5.6.4 (the first scan, 2026-11-22)
  had 14 and 10 High in grype in its controller and enforcer; `min_version: "5.7"` moved it.
- **Security report (2026-11-25, run 45570618056, from run 45550267826's scans):**

  | | Images | NeuVector Critical / High | Open after Chainguard's advisories | On KEV | Signed / signed SBOM |
  |---|---|---|---|---|---|
  | Deployed, standard | 40 | 1 / 46 | 0 / 10 | 0 | 40 / 40 |
  | Deployed, FIPS | 40 | 0 / 45 | 0 / 10 | 0 | 40 / 40 |
  | Optional packages, each mode | 84 | | 72 / 367 | 0 | 84 / 84 |

  The 10 open Highs are SeaweedFS's apache/thrift 0.24.0 (fixed upstream in 0.25.0, waiting
  on a SeaweedFS release and a Chainguard rebuild). Most of the optional packages' open
  Criticals are Chromium in `grafana-image-renderer` and Rails in GitLab EE; Chainguard has
  packaged both fixes (Chromium 158.0.8127.88-r0, GitLab 19.5.8-r0), and the nightly update
  moves the pins when image tags carry them. The rest are grype's handlebars false positive
  in GitLab's Web IDE assets, and graphicsmagick and activestorage, with no advisory yet.

## CI environment notes

These are kind-on-GitHub-Actions limits, not image problems:

- **One machine, several nodes.** A private repository's runner is one machine with 2 CPUs and
  7 GB (a public one: 4 CPUs, 16 GB). kind runs three workers on it, which share that CPU and memory, so tests lower requests (never limits) to fit.
- **Shared kernel limits.** The nodes share the runner's kernel, so the job raises inotify
  limits (NeuVector's enforcers: "too many open files").
- **Disk space.** The job frees disk space first, because large images on four nodes filled
  the disk.
- **Rate limits.** Lookups of Flux releases on `api.github.com` use the job's token, since
  parallel jobs share the anonymous rate limit.
- **Package charts come from a mirror, not repo1.** compat.yml's plan job fetches every
  package repository at the tag Big Bang pins once per Big Bang version
  (`scripts/bbmirror.py`, cached with the Big Bang clone), and each kind test's Flux clones
  them from the runner (`git http-backend` on the kind network's gateway). An upgrade
  test's older release is fetched into the mirror, with retries, before it is installed. A
  repository the mirror can't get stays on repo1. `bb-compat.py --no-git-mirror` turns it off.
- **So do Flux's own manifests.** `kubectl apply -k` fetched `base/flux` from repo1 in every
  test (all 106 jobs of a run failed there, 2026-12-06); `bb-compat.py` `local_flux` points the
  test's copy at the cached Big Bang clone. The installer tests still fetch it, as a site does.
- **No cluster without every image.** compat.yml's `images` job runs `bb-convert.py --missing`
  first: an image the org has no tag for would fail every test the same way.
- **Known flakes are retried.** A kind test reruns once when repo1.dso.mil refuses the
  runner (a source that can't fetch for 10 minutes ends the first try; the retry waits up to
  10 minutes for repo1 to answer, and a test that still can't fetch is recorded as `error`,
  not `fail`, as is one whose Flux install timed out reaching repo1); a build reruns once on a transient package-fetch error; a GHCR push is tried
  three times, 30 seconds apart.

### Large tests

<!-- compat-flags -->
Tests with `large: true`: `gitlab`, `gitlab-runner`. Tests with `registry1: true`: `vault-upgrade`. Tests with `weekly_and_release: true`: `release-upgrade-oldest`.
<!-- /compat-flags -->

A compat file with `large: true` (GitLab, GitLab Runner) needs more memory and time than
the other tests (`timeout:` in seconds; the job gets 90 minutes). It runs in the weekly
`compat.yml` schedule (Sunday 06:00 UTC), on a pull request that changes its
`compat/<test>.yaml`, and, standard only, on a release PR (a new `BIGBANG_VERSION`, until
it has passed on that version) and on a pull request whose standard overlay changes its
package beyond the digests (a FIPS-only change waits for the weekly run). The release PR's
`results-gate` (`--base`) requires its standard pass, so GitLab gates a new Big Bang;
every other pull request's gate leaves it out, since they don't run it. By hand
from main: `gh workflow run compat.yml --ref main -f tests=gitlab,gitlab-runner`. A manual
run from another branch fails at the Chainguard login: the CI identity trusts main and pull
requests only.

A pull request runs only the tests its change reaches (`scripts/compat-plan.py`): a changed
`compat/<test>.yaml` (both modes), the tests that enable a package whose overlay changed beyond
its digests (in that overlay's mode), the tests that use a changed `compat/support/` file, the
installer tests for `scripts/bb-install.py` and `scripts/bbinstall/`, and the smoke tests
<!-- smoke-tests -->
(`kyverno-enforce`, `metrics-server`, `object-storage`, `keycloak`, `kiali`, `velero`)
<!-- /smoke-tests -->
for harness, Flux, mapping and digest-only changes. GitLab stays out of that list. Docs
and unit tests run none. A new `BIGBANG_VERSION` and the weekly schedule run every test (a
release PR: the large ones standard only); a new
push to a pull request cancels its older run. A full run is ~70 jobs and ~600 runner minutes,
so the selection keeps a month's pull requests within the Actions allowance.

### Big Bang's next release on kind

While Big Bang has an untagged `release-X.Y.Z` branch, `bigbang-preview.yml` also calls
`compat.yml` with `bigbang_ref` set to it. The plan job clones that ref with every package
and rediscovers its images; each test job puts that discovery and the ref in place of
`discovery/images.json` and `BIGBANG_VERSION` in its own checkout (nothing is committed),
so `bb-compat.py` converts the overlays and Flux for the ref. With no `tests` it runs
`compat-plan.py`'s `PREVIEW` handful: `kyverno-enforce` in both modes, `metrics-server`,
`release-upgrade`, `release-upgrade-keycloak` and `release-upgrade-mattermost` (the newest
release of this repo upgraded to the branch, the last two with data across Keycloak's and
Mattermost's migrations), and `installer-upgrade-to` (this tree's installer between the
published releases), standard mode, on standard runners. A manual dispatch of
`bigbang-preview.yml` has its own concurrency group and never cancels the daily run. The results go in the ref's preview issue, and are marked `preview` so the table
above never shows them. By hand, from main: `gh workflow run compat.yml --ref main -f
bigbang_ref=release-X.Y.Z` (add `-f tests=<names>` for others).

The MinIO server has no kind test. The reference org's file in `orgs/` keeps it on Iron Bank, and CI has no
registry1 credentials. The MinIO operator does: `compat/minio-operator.yaml` passed on
Big Bang 4.0.0. Mattermost is not large: `compat/mattermost.yaml` runs the server with
the operator built here, PostgreSQL from `compat/support/app-deps.py` and files on SeaweedFS.
