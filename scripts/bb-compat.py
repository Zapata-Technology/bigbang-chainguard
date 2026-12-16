#!/usr/bin/env python3
"""Deploy one Big Bang package on Chainguard images and check that it runs.

Rendering proves the overlays name the right images; this proves the package works
with them. Used for upgrades the mapping doesn't make on its own (a newer major or
minor than Big Bang pins): a compat/<test>.yaml file holds the trial mapping and
which packages to deploy.

  bb-compat.py compat/vault-2.yaml [--fips] [--timeout 1500]

Against the current kubectl context (a throwaway kind cluster; the compat workflow
creates one per test):
  1. bb-convert.py with the compat file's `images` over the mapping, into a temp dir
  2. Flux from the generated flux/ kustomization
  3. Big Bang (work/bigbang/chart) with the overlays and only the test's packages
  4. wait until every HelmRelease is Ready and the test namespaces' pods are Ready
  5. report each pod's images and status; on failure, events and logs
  6. fail on any OOM kill, and keep every pod's logs and the cluster's state ($COMPAT_DIAG)
While it waits, a watcher reads every container's log: it prints the first error line
each one logs (LIVE) and stops the test early on a failure that waiting won't fix.

An upgrade test (`upgrade_from`) first installs Big Bang with an older mapping (e.g.
Iron Bank's Vault 1.21), runs its checks (write data), then upgrades to the test's
mapping and checks again (read the data back). With `release: previous` it starts from
the newest release's overlays and Flux instead (what a site upgrading from its pinned
release runs), and fails if a pod still runs an image digest that release had and this
tree doesn't. `upgrade_from.values` adds values to the starting install only, from a
mapping or a release (a release on Big Bang 3 takes Big Bang 3's keys); a `values_files` overlay
($COMPAT_OUT/overlays/...) comes from the release on that install. Data a test must not
lose: write it in upgrade_from.check, read it back in check
(compat/release-upgrade-keycloak.yaml, compat/support/upgrade-data.py).

An installer test with `installer_release: previous-bigbang` (or `previous`) instead
installs a published release with that release's own bb-install.py and overlays (the
newest release of the Big Bang version before the newest release's; or the release just
before the newest), then runs this tree's `bb-install.py upgrade --to <newest release>`:
the download, checksum and signature check, and handoff to the release's installer, on a
real cluster. `before_upgrade` runs on the first release's install (write data, as
upgrade_from.check does); checks see the two tags as $COMPAT_FROM_RELEASE and
$COMPAT_TO_RELEASE (compat/installer-upgrade-to.yaml).

`upgrade_from.release: previous-bigbang` starts a release upgrade from the newest release
of the Big Bang version before this tree's instead of the newest release, so the
packages' versions (and their database migrations) change in the upgrade
(compat/release-upgrade-mattermost.yaml). `release: oldest-supported` starts from the newest
release of the Big Bang minor two before this tree's (N-2: a site that skipped a release;
compat/release-upgrade-oldest.yaml), and a release tag (`release: 4.0.0-cg.29`) from that
release.

Pull credentials come from the environment and are never printed:
  CGR_TOKEN                   cgr.dev token (chainctl auth token --audience cgr.dev)
  GHCR_USER, GHCR_TOKEN       for BUILD_REGISTRY on ghcr.io (optional)
  REGISTRY1_USERNAME, REGISTRY1_PASSWORD
                              Iron Bank, for tests marked `registry1: true`; without
                              them such a test is SKIPPED (exit 0), not failed
"""
import argparse
import atexit
import copy
import io
import json
import os
import re
import signal
import subprocess
import sys
import tarfile
import tempfile

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from bbcommon import (ROOT, bigbang_packages, build_registry, deep_merge, git_network, is_bigbang4,  # noqa: E402
                      load_build, load_mapping, running_image_problems)
from orgtags import org_name  # noqa: E402
from bbcluster import (PodLogKeeper, dockerconfig, hr_namespaces, images_running,  # noqa: E402
                       install_flux, kubectl, reconcile_helmreleases, report, sh, wait_ready)
from release import previous_tag  # noqa: E402
from bbinstall import releases  # noqa: E402
import bbmirror  # noqa: E402


def test_values(chart_values, enable):
    """Turn off every package Big Bang enables by default (true or "auto", like metricsServer),
    then turn on the test's (package names, e.g. [kyverno, headlamp]). Big Bang 4 turns
    on Istio's ambient mode by default, which needs istiod: a test without istiod turns it
    off. A Big Bang 3.x chart (a release-upgrade test's starting point) gets 3.x keys."""
    vals = {"domain": "bigbang.test", "networkPolicies": {"enabled": False}}
    keys = {k.split(".")[-1]: k for k in bigbang_packages(chart_values)}
    for key, v in bigbang_packages(chart_values).items():
        if v.get("enabled") not in (False, None):
            set_key(vals, key, {"enabled": False})
    for name in enable:
        set_key(vals, keys.get(name, name), {"enabled": True})
    if is_bigbang4(chart_values) and "istiod" not in enable:
        vals["istio"] = {"ambient": {"enabled": False}}
    return vals


def set_key(values, key, value):
    """values[a][b] = value (merged) for the Big Bang key "a.b"."""
    node = values
    for k in key.split("."):
        node = node.setdefault(k, {})
    node.update(value)


def legacy_values(values, chart_values):
    """Test values written for Big Bang 4 (packages.<name>) moved to a Big Bang 3.x chart's
    keys (<name> or addons.<name>), for a release-upgrade test's starting point."""
    if is_bigbang4(chart_values):
        return values
    keys = {k.split(".")[-1]: k for k in bigbang_packages(chart_values)}
    out = {k: v for k, v in values.items() if k != "packages"}
    for name, v in (values.get("packages") or {}).items():
        set_key(out, keys.get(name, name), v)
    return out


def starting_values(values, frm):
    """The starting install's values for an `upgrade_from.images` test: the test's values
    with upgrade_from.values over them, so a starting image can be given settings the
    upgrade doesn't keep (compat/vault-upgrade-upstream.yaml turns off Big Bang's Vault
    post-start hook, which needs curl, for upstream's hashicorp/vault). `values` is unchanged."""
    return deep_merge(copy.deepcopy(values), frm.get("values") or {})


def test_namespaces(test):
    """The test's namespaces, or every namespace with a Big Bang HelmRelease (none
    before Big Bang is installed)."""
    if test.get("namespaces"):
        return list(test["namespaces"])
    try:
        return hr_namespaces()
    except SystemExit:
        return []


def oom_problems(exits):
    """PROBLEM lines for containers the kernel killed for memory, from PodLogKeeper.exits.
    A test fails on one even if the pod restarted and came up: the package doesn't fit
    its memory limit."""
    return [f"{ns}/{pod} container {c} was OOMKilled (exit {code}): its memory limit is too low"
            for (ns, pod, c), (reason, code) in sorted(exits.items()) if reason == "OOMKilled"]


def credentials():
    regs = []
    if os.environ.get("CGR_TOKEN"):
        regs.append(("cgr.dev", "_token", os.environ["CGR_TOKEN"]))
    if os.environ.get("GHCR_TOKEN"):
        regs.append(("ghcr.io", os.environ.get("GHCR_USER", "x"), os.environ["GHCR_TOKEN"]))
    if os.environ.get("REGISTRY1_USERNAME") and os.environ.get("REGISTRY1_PASSWORD"):
        regs.append(("registry1.dso.mil", os.environ["REGISTRY1_USERNAME"], os.environ["REGISTRY1_PASSWORD"]))
    if not regs:
        raise SystemExit("set CGR_TOKEN (and GHCR_TOKEN for BUILD_REGISTRY images)")
    values = {"registryCredentials": [{"registry": r, "username": u, "password": p} for r, u, p in regs]}
    return values, dockerconfig(regs)


REGISTRY1_ENV = ("REGISTRY1_USERNAME", "REGISTRY1_PASSWORD")


def registry1_skip(test, env):
    """Why a test that pulls from Iron Bank (`registry1: true`) can't run with `env`, or
    None. Without an Iron Bank account the test is skipped, not failed: the missing
    secret is the repository's to add, not a problem with the images."""
    missing = [k for k in REGISTRY1_ENV if not env.get(k)]
    if not test.get("registry1") or not missing:
        return None
    return f"needs Iron Bank pulls (registry1: true); {' and '.join(missing)} not set"


def remote_tags(ls_remote, head):
    """Tags in `git ls-remote --tags` output, but those at commit `head` (this tree's own
    release, once release.yml has tagged main)."""
    at = {}
    for line in ls_remote.splitlines():
        sha, ref = line.split("\t")
        tag = ref.removeprefix("refs/tags/")
        if tag.endswith("^{}"):
            at[tag[:-3]] = sha   # an annotated tag's commit
        else:
            at.setdefault(tag, sha)
    return [t for t, sha in at.items() if sha != head]


def release_before(ls_remote, head, older_than=None):
    """The newest release tag (from `git ls-remote --tags` output) not at commit `head`: on
    a pull request that is the release sites run now; on main, once the release workflow
    has tagged it, the one before. With `older_than` (a Big Bang version), the newest
    release of an older Big Bang version: an upgrade that moves the packages' versions."""
    tags = remote_tags(ls_remote, head)
    if older_than:
        tags = [t for t in tags if releases.tag_key(t)
                and releases.version_key(releases.bigbang_of(t)) < releases.version_key(older_than)]
    return previous_tag(tags)


def oldest_supported(ls_remote, head, bigbang, back=2):
    """The newest release of the Big Bang minor `back` minors before `bigbang`'s (N-2 by
    default), counting the minors this repo released (4.1 -> 4.0 -> 3.35: a major's first
    minor follows the last one of the major before). A site that skipped a release or two
    upgrades from there. None when this repo has no release that old."""
    current = releases.version_key(bigbang)[:2]
    minors = sorted({releases.tag_key(t)[:2] for t in remote_tags(ls_remote, head) if releases.tag_key(t)
                     and releases.tag_key(t)[:2] < current}, reverse=True)
    if len(minors) < back:
        return None
    want = minors[back - 1]
    return previous_tag([t for t in remote_tags(ls_remote, head)
                         if releases.tag_key(t) and releases.tag_key(t)[:2] == want])


# upgrade_from.release: where a release upgrade starts. A tag (4.0.0-cg.29) pins one.
RELEASE_STARTS = ("previous", "previous-bigbang", "oldest-supported")


def release_start(start, ls_remote, head, bigbang):
    """The release tag `upgrade_from.release: <start>` names (see fetch_release), or None."""
    if start == "previous":
        return release_before(ls_remote, head)
    if start == "previous-bigbang":
        return release_before(ls_remote, head, bigbang)
    if start == "oldest-supported":
        return oldest_supported(ls_remote, head, bigbang)
    if releases.tag_key(start):
        return start if start in remote_tags(ls_remote, "") else None
    raise SystemExit(f"upgrade_from.release: {start!r} isn't {', '.join(RELEASE_STARTS)} or a release tag")


BIGBANG_GIT = "https://repo1.dso.mil/big-bang/bigbang.git"


def local_flux(out, bigbang):
    """Point the flux/ and flux-fips/ kustomizations in `out` at the Big Bang clone `bigbang`
    instead of the same files on repo1.dso.mil, which every test fetched again with
    `kubectl apply -k`: an unreachable repo1 failed all 106 jobs of a run there (2026-12-06).
    Only the kind tests' own copies; the installer tests fetch it as a site does."""
    for name in ("flux", "flux-fips"):
        path = os.path.join(out, name, "kustomization.yaml")
        if not os.path.exists(path):
            continue
        k = yaml.safe_load(open(path, encoding="utf-8"))
        for i, r in enumerate(k.get("resources", [])):
            m = re.fullmatch(re.escape(BIGBANG_GIT) + r"//([\w./-]+)\?ref=.+", r)
            base = m and os.path.join(bigbang, *m[1].split("/"))
            if base and os.path.isdir(base):
                # kustomize refuses an absolute base, and resolves links before comparing paths.
                k["resources"][i] = os.path.relpath(os.path.realpath(base),
                                                    os.path.realpath(os.path.dirname(path))).replace(os.sep, "/")
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(k, f)


def fetch_release(dest, start="previous"):
    """Extract the previous release's overlays, Flux kustomizations and BIGBANG_VERSION
    into `dest` (git archive of its tag; works in a shallow checkout). `start`: previous
    (the newest release), previous-bigbang (the newest release of the Big Bang version
    before this tree's: its packages' versions change in the upgrade, so their database
    migrations run), oldest-supported (the newest release of the Big Bang minor two before
    this tree's: a site that skipped releases), or a release tag (4.0.0-cg.29: that one).
    Returns the tag and the Big Bang chart it deploys: work/bigbang's when the versions
    match, else a clone of its Big Bang tag."""
    if start not in RELEASE_STARTS and not releases.tag_key(start):
        raise SystemExit(f"upgrade_from.release: {start!r} isn't {', '.join(RELEASE_STARTS)} or a release tag")
    bigbang = open(os.path.join(ROOT, "BIGBANG_VERSION")).read().strip()
    head = sh("git", "-C", ROOT, "rev-parse", "HEAD", capture=True).strip()
    tag = release_start(start, sh("git", "-C", ROOT, "ls-remote", "--tags", "origin", capture=True), head, bigbang)
    if not tag:
        raise SystemExit(f"upgrade_from.release: {start}: no release to upgrade from")
    sh("git", "-C", ROOT, "fetch", "-q", "--depth", "1", "origin", f"refs/tags/{tag}:refs/tags/{tag}")
    archive = subprocess.run(["git", "-C", ROOT, "archive", "--format=tar", tag, "overlays", "flux", "flux-fips",
                              "BIGBANG_VERSION"], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
        tf.extractall(dest, filter="data")
    version = open(os.path.join(dest, "BIGBANG_VERSION")).read().strip()
    if version == open(os.path.join(ROOT, "BIGBANG_VERSION")).read().strip():
        return tag, None
    chart = os.path.join(dest, "bigbang")
    for _ in range(4):   # repo1.dso.mil intermittently refuses GitHub runners
        if git_network("clone", "-q", "--depth", "1", "--branch", version, BIGBANG_GIT, chart).returncode == 0:
            return tag, os.path.join(chart, "chart")
        sh("rm", "-rf", chart, check=False)
    raise SystemExit(f"upgrade_from.release: cloning Big Bang {version} (what {tag} deploys) failed")


DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def stale_images(running, old_dirs, new_dirs):
    """Running images (refs) pinned to a digest the old release's overlays/Flux had and
    the new ones don't: a pod Flux didn't roll to the upgrade's image."""
    def digests(dirs):
        found = set()
        for d in dirs:
            for base, _, files in os.walk(d):
                for f in files:
                    if f.endswith(".yaml"):
                        found |= set(DIGEST.findall(open(os.path.join(base, f), encoding="utf-8").read()))
        return found
    retired = digests(old_dirs) - digests(new_dirs)
    return sorted(i for i in running if any(d in i for d in retired)), len(retired)


def convert(overlay, out, keys):
    """bb-convert.py with the mapping overlay `overlay` into `out`; print the rows for `keys`."""
    rc = subprocess.run([sys.executable, os.path.join(HERE, "bb-convert.py"), "--mapping-overlay", overlay,
                         "--out", out]).returncode
    if rc not in (0, 3):
        raise SystemExit("bb-convert failed with the trial mapping (see above)")
    for ln in open(os.path.join(out, "docs", "images.md"), encoding="utf-8"):
        if any(k in ln for k in keys):
            print(ln.rstrip())


# A test's own shell commands (setup, check, upgrade, debug) each get a limit. The longest
# legitimate one waits on two 600 s steps (fs-backup's backup, then restore); a command that
# hangs past this fails with its output, before compat.yml's job limit cancels the job and
# takes the RESULT line and the diag/ evidence with it.
STEP_TIMEOUT = 1800
DEBUG_TIMEOUT = 300


def shell(cmd, env, capture=False, timeout=STEP_TIMEOUT):
    """Run one of a test's shell commands with a limit: a CompletedProcess, returncode 124
    (as timeout(1)) and a message when it ran out of time. The command runs in its own
    process group, killed whole at the limit: killing only the shell would leave a
    `kubectl exec` holding the output pipe open, and the harness would hang on it anyway."""
    pipe = subprocess.PIPE if capture else None
    p = subprocess.Popen(cmd, shell=True, cwd=ROOT, env=env, stdout=pipe, stderr=pipe, text=True,
                         start_new_session=(os.name == "posix"))
    try:
        out, err = p.communicate(timeout=timeout)
        return subprocess.CompletedProcess(cmd, p.returncode, out, err)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            os.killpg(p.pid, signal.SIGKILL)
        else:   # Windows: the same, for cmd.exe's children
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        out, err = p.communicate()
        msg = f"timed out after {timeout} s: {cmd}"
        print(f"TIMEOUT: {msg}", flush=True)
        return subprocess.CompletedProcess(cmd, 124, out or "", (err or "") + f"\n{msg}\n")


def run_debug(test, out):
    """`debug`: shell commands whose output helps explain a result (e.g. the sidecar
    injector's config); run whatever the outcome."""
    for cmd in test.get("debug", []):
        print(f"\n== debug: {cmd}")
        p = shell(cmd, dict(os.environ, COMPAT_OUT=out), capture=True, timeout=DEBUG_TIMEOUT)
        print((p.stdout + p.stderr)[-4000:])


def run_checks(cmds, out, fips):
    """Run `check`-style commands; True when every one exits 0."""
    ok = True
    for cmd in cmds:
        print(f"\n== check: {cmd}", flush=True)
        p = shell(cmd, dict(os.environ, COMPAT_OUT=out, COMPAT_FIPS="1" if fips else ""), capture=True)
        print((p.stdout + p.stderr)[-2000:])
        if p.returncode:
            ok = False
            print(f"CHECK FAILED ({p.returncode}): {cmd}")
    return ok


def values_file(f, out, overlays):
    """A `values_files` entry's path. One of the generated overlays ($COMPAT_OUT/overlays/...,
    e.g. values-object-storage.yaml) comes from the overlays being installed: a release's
    own on a release-upgrade test's starting install, as the site upgrading ran it, when
    that release has the file. Everything else (files `setup` wrote) is $COMPAT_OUT's."""
    rel = f.removeprefix("$COMPAT_OUT/")
    if rel.startswith("overlays/") and os.path.exists(os.path.join(overlays, rel)):
        return os.path.join(overlays, rel)
    return f.replace("$COMPAT_OUT", out)


def helm_bigbang(a, test, overlays, out, tv, creds, label, chart=None):
    """helm upgrade -i Big Bang with the overlays in `overlays` (a bb-convert output dir,
    or a release's files), from `chart` (default: work/bigbang's)."""
    args = ["-f", os.path.join(overlays, "overlays", "values-chainguard.yaml")]
    if a.fips:
        args += ["-f", os.path.join(overlays, "overlays", "values-chainguard-fips.yaml")]
    for f in test.get("values_files", []):
        args += ["-f", values_file(f, out, overlays)]
    print(f"\n== bigbang ({'FIPS' if a.fips else 'standard'}{label}): {', '.join(test.get('enable', []))}",
          flush=True)
    sh("helm", "upgrade", "-i", "bigbang", chart or os.path.join(a.bigbang, "chart"), "-n", "bigbang",
       "--create-namespace",
       *args, "-f", tv, "-f", creds, "--timeout", "10m", capture=True)


def upgrade(a, test, out, tv, creds, abort):
    """`upgrade_from`: Big Bang was installed with the mapping the upgrade starts from.
    Wait for it, run upgrade_from.check against it (e.g. write data), then upgrade Big
    Bang to the test's mapping (`out`) and run upgrade_from.upgrade (e.g. delete a
    StatefulSet pod whose update strategy is OnDelete). False if any of that failed."""
    frm = test["upgrade_from"]
    namespaces = test.get("namespaces") or hr_namespaces()
    ready, problems = wait_ready(namespaces, a.timeout, abort)
    ok = report(namespaces, test.get("no_pods", False)) and ready
    for p in problems:
        print("PROBLEM:", p)
    if not (ok and run_checks(frm.get("check", []), out, a.fips)):
        return False
    if frm.get("release"):
        # The release's Flux first, as a site upgrading does (bb-install.py applies flux/
        # before Big Bang): the new controllers must reconcile the new chart.
        print("\n== flux (upgrade)", flush=True)
        if not install_flux(os.path.join(out, "flux-fips" if a.fips else "flux"), small_cluster=True):
            print("PROBLEM: Flux from this tree did not become ready")
            return False
    helm_bigbang(a, test, out, out, tv, creds, ", upgrade")
    # New values that reach a package only through its values Secret don't change its
    # HelmRelease: have Flux apply them now, not at its interval (after the checks).
    late = reconcile_helmreleases()
    if late:
        print(f"note: Flux hadn't reconciled {', '.join(late)} yet; waiting for them as usual", flush=True)
    env = dict(os.environ, COMPAT_OUT=out, COMPAT_FIPS="1" if a.fips else "")
    for cmd in frm.get("upgrade", []):
        print(f"\n== upgrade: {cmd}", flush=True)
        if shell(cmd, env).returncode:
            print(f"CHECK FAILED: upgrade step {cmd}")
            return False
    return True


def release_pair(tags, start):
    """(release to install first, release to upgrade to) from the published tags, newest
    first: `previous-bigbang` starts from the newest release of an older Big Bang version
    than the newest release's, `previous` from the release just before the newest."""
    if not tags:
        raise SystemExit("installer_release: no published releases")
    target = tags[0]
    if start == "previous":
        older = tags[1:2]
    elif start == "previous-bigbang":
        older = [t for t in tags if releases.version_key(releases.bigbang_of(t))
                 < releases.version_key(releases.bigbang_of(target))][:1]
    else:
        raise SystemExit(f"installer_release: {start!r} isn't previous or previous-bigbang")
    if not older:
        raise SystemExit(f"installer_release: {start}: no release to start from before {target}")
    return older[0], target


def run_installer(a, test, out):
    """Install with bb-install.py from the regenerated overlays in `out`: a site file
    from the test's packages and values, credentials only through the environment, and
    the chart the way a user gets it (no --chart: downloaded from repo1)."""
    chart = os.path.join(a.bigbang, "chart")
    values = test_values(yaml.safe_load(open(os.path.join(chart, "values.yaml"))), test.get("enable", []))
    deep_merge(values, test.get("values", {}) or {})
    site = os.path.join(out, "site.yaml")
    yaml.safe_dump(values, open(site, "w"))
    env = dict(os.environ)
    if os.environ.get("CGR_TOKEN"):
        env.update(CGR_USERNAME="_token", CGR_PASSWORD=os.environ["CGR_TOKEN"])
    if os.environ.get("GHCR_TOKEN"):
        # A token alone, the way a site's read-only bot account logs in: the installer's
        # pull check proves the registry takes it with no particular username.
        env["BUILD_REGISTRY_TOKEN"] = os.environ["GHCR_TOKEN"]
        for k in ("BUILD_REGISTRY_USERNAME", "BUILD_REGISTRY_PASSWORD"):
            env.pop(k, None)
    base = [sys.executable, os.path.join(HERE, "bb-install.py"), "--overlays", out]
    flags = ["--site", site, "--small-cluster", "--yes", "--timeout", str(a.timeout)] + (["--fips"] if a.fips else [])
    if test.get("installer_release"):
        return run_installer_release(a, test, flags, env, out)
    install = base + ["install"] + flags + test.get("installer_args", [])
    print(f"\n== bb-install.py install ({'FIPS' if a.fips else 'standard'})", flush=True)
    rc = subprocess.run(install, env=env, cwd=ROOT).returncode
    print(f"\n== bb-install.py status (install exited {rc})", flush=True)
    subprocess.run(base + ["status"], env=env, cwd=ROOT)
    if rc:
        print(f"PROBLEM: bb-install.py install exited {rc}")


def run_installer_release(a, test, flags, env, out):
    """`installer_release`: install a published release with its own installer, run the
    test's `before_upgrade` commands on it (write data), then upgrade --to the newest
    release with this tree's."""
    repo = releases.release_repo()
    start, target = release_pair(releases.list_releases(repo), test["installer_release"])
    os.environ.update(COMPAT_FROM_RELEASE=start, COMPAT_TO_RELEASE=target)   # for the checks
    root, verified, note = releases.fetch_release(repo, start)
    print(f"\n== release {start} ({note})", flush=True)
    old = [sys.executable, os.path.join(root, "scripts", "bb-install.py")]
    print(f"\n== {start}'s bb-install.py install ({'FIPS' if a.fips else 'standard'})", flush=True)
    rc = subprocess.run(old + ["install"] + flags, env=env, cwd=root).returncode
    if rc:
        print(f"PROBLEM: release {start}'s bb-install.py install exited {rc}")
        return
    if not run_checks(test.get("before_upgrade", []), out, a.fips):
        print(f"PROBLEM: before_upgrade failed on release {start}; not upgrading")
        return
    # This tree's installer, as a site with this checkout (or a newer release) runs it.
    new = [sys.executable, os.path.join(HERE, "bb-install.py")]
    print(f"\n== bb-install.py upgrade --to {target} (from {start})", flush=True)
    rc = subprocess.run(new + ["upgrade", "--to", target] + flags, env=env, cwd=ROOT).returncode
    print(f"\n== bb-install.py status (upgrade exited {rc})", flush=True)
    subprocess.run(new + ["status"], env=env, cwd=ROOT)
    if rc:
        print(f"PROBLEM: bb-install.py upgrade --to {target} exited {rc}")


# A fixed port, so a second run on the same cluster (compat.yml's retry) serves the URLs
# the first run's GitRepositories already name.
MIRROR_PORT = 18418


def git_mirror(a):
    """(mirror dir, URL the kind cluster reaches it at), serving it; None off kind (a site's
    own cluster can't reach this machine) or when the kind network has no IPv4 gateway."""
    if not a.kind_cluster or a.no_git_mirror:
        return None
    host = bbmirror.kind_gateway()
    if not host:
        print("git mirror: no kind network gateway; Flux clones from repo1.dso.mil")
        return None
    dest = os.path.join(a.bigbang, ".git-mirror")
    os.makedirs(dest, exist_ok=True)
    try:
        server = bbmirror.serve(dest, port=MIRROR_PORT)
    except OSError:
        server = bbmirror.serve(dest)
    return dest, f"http://{host}:{server.server_port}"


def use_mirror(values, chart_values, mirror, label=""):
    """Serve the packages in `values` (overrides on `chart_values`) from the mirror."""
    if mirror:
        served = bbmirror.rewrite(values, chart_values, *mirror)
        print(f"git mirror{label}: {len(served)} package repositories served from {mirror[1]}", flush=True)
    return values


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("compat", help="compat/<test>.yaml")
    ap.add_argument("--fips", action="store_true", help="deploy with the FIPS overlay too")
    ap.add_argument("--timeout", type=int, default=1500, help="seconds to wait for the package (default 1500)")
    ap.add_argument("--bigbang", default=os.path.join(ROOT, "work", "bigbang"))
    ap.add_argument("--kind-cluster", default=os.environ.get("KIND_CLUSTER"),
                    help="load images this repo builds into this kind cluster instead of pulling them")
    ap.add_argument("--no-git-mirror", action="store_true",
                    help="let Flux clone the package charts from repo1.dso.mil (scripts/bbmirror.py)")
    a = ap.parse_args()

    spec = yaml.safe_load(open(a.compat))
    test = spec.get("test", {})
    # `timeout`: seconds to wait for a slow package (GitLab); `large`: compat.yml runs
    # the test weekly and on demand, not on pull requests; `registry1`: the test pulls
    # from Iron Bank, and is skipped without an Iron Bank login.
    a.timeout = test.get("timeout", a.timeout)
    name, mode = os.path.basename(a.compat), "FIPS" if a.fips else "standard"
    skip = registry1_skip(test, os.environ)
    if skip:
        print(f"\nRESULT {name} ({mode}): SKIPPED ({skip})")
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::notice title=SKIPPED {name} ({mode})::{skip}")
        return 0
    out = tempfile.mkdtemp(prefix="bb-compat-")
    print(f"== {os.path.basename(a.compat)}: trial mapping {json.dumps(spec.get('images', {}))}", flush=True)
    # Every pod's logs, kept while the test runs, plus the cluster's state at the end:
    # $COMPAT_DIAG (compat.yml uploads it as the job's artifact), else <out>/diag.
    diag = os.environ.get("COMPAT_DIAG") or os.path.join(out, "diag")
    # Without an Iron Bank login, a documented Iron Bank leftover (GitLab's upgrade check on
    # UBI) can't be pulled here; that is expected, not a reason to stop the test.
    no_registry1 = not all(os.environ.get(k) for k in REGISTRY1_ENV)
    keeper = PodLogKeeper(lambda: test_namespaces(test) + ["flux-system"], diag,
                          unpullable=lambda image: no_registry1 and image.startswith("registry1.dso.mil/")).start()
    atexit.register(keeper.finish)

    # Images the trial mapping builds (`build:`, with an optional `version` line): generate,
    # build and smoke-test them here and load them into kind, so an upgrade is tested
    # before anything is pushed. Before bb-convert, which reads their build.yaml.
    for m in spec.get("images", {}).values():
        if isinstance(m, dict) and m.get("build"):
            build = m["build"]
            print(f"\n== build {build}", flush=True)
            version = ["--version", str(m["version"])] if m.get("version") else []
            rc = subprocess.run([sys.executable, os.path.join(HERE, "bb-build.py"), build, *version,
                                 "--build", "--test", "--force"]).returncode
            if rc:
                raise SystemExit(f"\nRESULT: building {build} failed (see above); nothing was deployed")
            img = load_build(build)["image"]["fips" if a.fips else "standard"]
            ref = f"{build_registry() or 'bb-local'}/{img['name']}:{img['tag']}"
            if a.kind_cluster:
                sh("kind", "load", "docker-image", ref, "--name", a.kind_cluster, capture=True)
                print(f"loaded {ref} into kind/{a.kind_cluster}")

    convert(a.compat, out, spec.get("images", {}))
    # `upgrade_from.images`: the mapping the upgrade starts from, over mapping.yaml (not
    # over the test's `images`), converted into its own directory.
    first, first_chart, release, upgraded = None, None, None, True
    if test.get("upgrade_from"):
        if test.get("installer"):
            raise SystemExit("upgrade_from is not supported with installer: true")
        first = tempfile.mkdtemp(prefix="bb-compat-from-")
    if test.get("upgrade_from", {}).get("release"):
        release, first_chart = fetch_release(first, test["upgrade_from"]["release"])
        print(f"\n== upgrade from: release {release}", flush=True)
    elif first:
        frm_images = test["upgrade_from"].get("images", {})
        print(f"\n== upgrade from: mapping {json.dumps(frm_images)}", flush=True)
        overlay = os.path.join(first, "upgrade-from.yaml")
        yaml.safe_dump({"images": frm_images}, open(overlay, "w"))
        convert(overlay, first, frm_images)

    if test.get("installer"):
        # `installer: true`: deploy with scripts/bb-install.py exactly as a user would,
        # then check the result like any other test.
        run_installer(a, test, out)
    else:
        cred_values, dockercfg = credentials()
        secrets = tempfile.mkdtemp(prefix="bb-compat-secrets-")
        try:
            creds = os.path.join(secrets, "creds.yaml")
            yaml.safe_dump(cred_values, open(creds, "w"))
            dcj = os.path.join(secrets, "config.json")
            json.dump(dockercfg, open(dcj, "w"))

            print("\n== flux", flush=True)
            local_flux(out, a.bigbang)
            if first:   # the starting release's own Big Bang, when it isn't this tree's
                local_flux(first, os.path.dirname(first_chart) if first_chart else a.bigbang)
            kubectl("create", "namespace", "flux-system", check=False)
            secret = kubectl("-n", "flux-system", "create", "secret", "generic", "private-registry",
                             "--type=kubernetes.io/dockerconfigjson", f"--from-file=.dockerconfigjson={dcj}",
                             "--dry-run=client", "-o", "yaml")
            sh("kubectl", "apply", "-f", "-", stdin=secret, capture=True)
            flux_dir = os.path.join(first if release else out, "flux-fips" if a.fips else "flux")
            if not install_flux(flux_dir, small_cluster=True):
                report(["flux-system"])
                print(kubectl("get", "events", "-n", "flux-system", "--sort-by=.lastTimestamp", check=False) or "")
                raise SystemExit("\nRESULT: Flux did not start (pods and events above); Big Bang was not deployed")

            # `setup`: commands run before Big Bang (e.g. deploy SeaweedFS and generate the
            # object-storage overlay). They get COMPAT_OUT (a scratch dir for files they write,
            # which `values_files` can name), COMPAT_DOCKERCFG (registry credentials for their
            # own pull secrets) and COMPAT_FIPS.
            env = dict(os.environ, COMPAT_OUT=out, COMPAT_DOCKERCFG=dcj, COMPAT_FIPS="1" if a.fips else "")
            for cmd in test.get("setup", []):
                print(f"\n== setup: {cmd}", flush=True)
                if shell(cmd, env).returncode:
                    raise SystemExit(f"\nRESULT {os.path.basename(a.compat)}: FAIL (setup failed: {cmd})")

            mirror = git_mirror(a)
            chart = os.path.join(a.bigbang, "chart")
            chart_values = yaml.safe_load(open(os.path.join(chart, "values.yaml")))
            values = test_values(chart_values, test.get("enable", []))
            deep_merge(values, test.get("values", {}) or {})
            use_mirror(values, chart_values, mirror)
            tv = os.path.join(secrets, "test.yaml")
            yaml.safe_dump(values, open(tv, "w"))
            # A release on an older Big Bang major installs with that chart's keys.
            tv_first = tv
            if first_chart:
                old = yaml.safe_load(open(os.path.join(first_chart, "values.yaml")))
                first_values = legacy_values(deep_merge(test_values(old, test.get("enable", [])),
                                                        test.get("values", {}) or {}), old)
                # upgrade_from.values: settings only the starting install needs, in its keys.
                deep_merge(first_values, test["upgrade_from"].get("values") or {})
                use_mirror(first_values, old, mirror, f" ({release or 'starting release'})")
                tv_first = os.path.join(secrets, "test-first.yaml")
                yaml.safe_dump(first_values, open(tv_first, "w"))
            elif first and test["upgrade_from"].get("values"):
                # upgrade_from.images: the same chart, so the same keys.
                tv_first = os.path.join(secrets, "test-first.yaml")
                yaml.safe_dump(starting_values(values, test["upgrade_from"]), open(tv_first, "w"))
            helm_bigbang(a, test, first or out, out, tv_first, creds, f", upgrade from {release or 'the old mapping'}"
                         if first else "", chart=first_chart)
            if first:
                upgraded = upgrade(a, test, out, tv, creds, keeper.abort_reasons)
        finally:
            for f in os.listdir(secrets):
                os.remove(os.path.join(secrets, f))
            os.rmdir(secrets)

    if not upgraded:
        run_debug(test, out)
        print(f"\nRESULT {name} ({mode}): FAIL (on the mapping the upgrade starts from, or upgrading it)")
        return 1
    # The log keeper ends the wait early on a failure waiting won't fix (an OOM kill, a
    # failed Job, an image that can't be pulled, a container crash-looping on an error).
    # A source that can't fetch for 10 minutes (repo1.dso.mil refusing the runner) ends the
    # wait with its PROBLEM line: compat.yml then runs the test once more on the same cluster,
    # instead of the job hitting its time limit and being cancelled.
    ready, problems = wait_ready(test.get("namespaces") or hr_namespaces(), a.timeout,
                                 keeper.abort_reasons, source_patience=600)
    namespaces = test.get("namespaces") or hr_namespaces()
    ok = report(namespaces, test.get("no_pods", False)) and ready
    for p in problems:
        print("PROBLEM:", p)
    if not ok:
        print("\n== recent events")
        for ns in namespaces + ["bigbang"]:
            print(kubectl("get", "events", "-n", ns, "--sort-by=.lastTimestamp", check=False) or "")
    run_debug(test, out)
    # `expect`: images (name:tag fragments) the test is about. A pass only covers the
    # ones that actually ran; the rest need the feature that uses them switched on.
    # Every image the test's namespaces and Flux run must be the conversion's: the org,
    # BUILD_REGISTRY or a documented Iron Bank leftover, and -fips in FIPS mode. This is
    # what catches images injected at runtime (Istio's istio-init sidecar).
    spec_images = set()
    for ns in namespaces + ["flux-system"]:
        out_ns = kubectl("get", "pod", "-n", ns, "-o", "json", check=False)
        for p in json.loads(out_ns)["items"] if out_ns else []:
            spec_images |= {c["image"] for c in p["spec"].get("initContainers", []) + p["spec"]["containers"]}
    org = org_name()
    policy = running_image_problems(spec_images, org, build_registry(),
                                    load_mapping(org, overlays=[a.compat]), fips=a.fips)
    for p in policy:
        print("IMAGE POLICY:", p)
    print(f"image policy: {len(spec_images)} images, {len(policy)} problems")
    ok = ok and not policy
    if release:
        sub = ["overlays", "flux-fips" if a.fips else "flux"]
        stale, retired = stale_images(spec_images, [os.path.join(first, s) for s in sub],
                                      [os.path.join(out, s) for s in sub])
        for i in stale:
            print(f"PROBLEM: still runs {i}, the image {release} pinned (not rolled by the upgrade)")
        print(f"release upgrade: {release} -> this tree; {retired} image digests changed, "
              f"{len(stale)} still running")
        ok = ok and not stale
    # `forbid_log`: a regex no pod in the test namespaces may log (e.g. S3 errors).
    if test.get("forbid_log"):
        rx = re.compile(test["forbid_log"])
        for ns in namespaces:
            out_ns = kubectl("get", "pod", "-n", ns, "-o", "jsonpath={.items[*].metadata.name}", check=False) or ""
            for pod in out_ns.split():
                logs = kubectl("logs", "-n", ns, pod, "--all-containers", "--tail=500", check=False) or ""
                hits = [ln for ln in logs.splitlines() if rx.search(ln)]
                if hits:
                    ok = False
                    print(f"FORBIDDEN LOG in {ns}/{pod}: {hits[0][:300]}")
    # `check`: shell commands that must succeed for a pass (e.g. an HTTPS request through
    # the gateway with the CA the installer made).
    ok = run_checks(test.get("check", []), out, a.fips) and ok
    # Every container that ended badly during the test (seen by the log keeper, so pods
    # since replaced count too); an OOM kill fails the test.
    keeper.finish()
    for (ns, pod, c), (reason, code) in sorted(keeper.exits.items()):
        print(f"EXITED: {ns}/{pod} {c}: {reason} (exit {code})")
    for p in oom_problems(keeper.exits):
        ok = False
        print("PROBLEM:", p)
    print(f"logs and cluster state: {diag}")
    running = images_running(namespaces)
    expect = test.get("expect", [])
    seen = [e for e in expect if any(e in i for i in running)]
    for e in expect:
        print(f"{'EXERCISED' if e in seen else 'NOT EXERCISED'}: {e}")
    # Some expected images need a feature the test doesn't turn on, but a test where none
    # ran tested nothing: istio-egress-gateway passed for weeks with its gateway never
    # rendered (Big Bang renders it only in ambient mode).
    if expect and not seen:
        ok = False
        print("PROBLEM: none of the expected images ran: the test deployed nothing it is about")
    print(f"\nRESULT {name} ({mode}): {'PASS' if ok else 'FAIL'}"
          + (f"; {len(seen)} of {len(expect)} expected images ran" if expect else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
