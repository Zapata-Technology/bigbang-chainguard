"""bb-compat.py's decisions that need no cluster: the Iron Bank skip, its credentials, and which images count as run."""
import json
import os
import sys

import yaml

import pytest
from conftest import load_script

compat = load_script("bb-compat")
BOTH = {"REGISTRY1_USERNAME": "u", "REGISTRY1_PASSWORD": "p"}


def test_registry1_skip_only_for_tests_that_need_it():
    assert compat.registry1_skip({}, {}) is None
    assert compat.registry1_skip({"registry1": True}, BOTH) is None
    why = compat.registry1_skip({"registry1": True}, {})
    assert "REGISTRY1_USERNAME and REGISTRY1_PASSWORD not set" in why
    assert compat.registry1_skip({"registry1": True}, {"REGISTRY1_USERNAME": "u"}).endswith("REGISTRY1_PASSWORD not set")


def test_registry1_test_without_credentials_is_skipped_before_anything_runs(tmp_path, monkeypatch, capsys):
    f = tmp_path / "needs-ironbank.yaml"
    f.write_text(yaml.safe_dump({"images": {"ironbank/x": {"build": "x"}},
                                 "test": {"registry1": True, "enable": ["addons.x"]}}))
    for k in compat.REGISTRY1_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    ran = []
    # Nothing may be built, converted or deployed: any subprocess call fails the test.
    monkeypatch.setattr(compat.subprocess, "run", lambda *a, **k: ran.append(a) or (_ for _ in ()).throw(AssertionError))
    monkeypatch.setattr(sys, "argv", ["bb-compat.py", str(f), "--fips"])
    assert compat.main() == 0
    out = capsys.readouterr().out
    assert "RESULT needs-ironbank.yaml (FIPS): SKIPPED (needs Iron Bank pulls" in out
    assert "::notice title=SKIPPED needs-ironbank.yaml (FIPS)::" in out
    assert not ran


def test_registry1_credentials_reach_the_cluster_pull_secret(monkeypatch):
    monkeypatch.setenv("CGR_TOKEN", "t")
    monkeypatch.delenv("GHCR_TOKEN", raising=False)
    for k, v in BOTH.items():
        monkeypatch.setenv(k, v)
    values, cfg = compat.credentials()
    assert [r["registry"] for r in values["registryCredentials"]] == ["cgr.dev", "registry1.dso.mil"]
    assert set(cfg["auths"]) == {"cgr.dev", "registry1.dso.mil"}
    monkeypatch.delenv("REGISTRY1_PASSWORD")
    values, _ = compat.credentials()
    assert [r["registry"] for r in values["registryCredentials"]] == ["cgr.dev"]


def test_only_started_containers_count_as_exercised():
    started_images = load_script("bbcluster").started_images
    def pod(status):
        return {"spec": {"initContainers": [{"name": "init", "image": "org/init:1"}],
                         "containers": [{"name": "app", "image": "org/app:1"}]},
                "status": status}
    assert started_images(pod({"phase": "Pending"})) == set()
    waiting = {"name": "app", "image": "org/app:1", "state": {"waiting": {"reason": "ImagePullBackOff"}}}
    failed_init = {"name": "init", "image": "org/init:1", "state": {"terminated": {"exitCode": 1}}}
    assert started_images(pod({"containerStatuses": [waiting], "initContainerStatuses": [failed_init]})) == set()
    done_init = {"name": "init", "image": "org/init:1", "state": {"terminated": {"exitCode": 0}}}
    running = {"name": "app", "image": "org/app@sha256:ab", "state": {"running": {}}}
    assert started_images(pod({"containerStatuses": [running], "initContainerStatuses": [done_init]})) == \
        {"org/init:1", "org/app:1", "org/app@sha256:ab"}


def _pod(name, statuses, containers=("app",)):
    return {"metadata": {"name": name},
            "spec": {"containers": [{"name": c, "image": f"org/{c}:1"} for c in containers]},
            "status": {"containerStatuses": statuses}}


def test_terminations_are_oom_kills_and_non_zero_exits_now_or_before_a_restart():
    terminations = load_script("bbcluster").terminations
    oom = {"name": "app", "restartCount": 2, "state": {"running": {}},
           "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}}}
    assert terminations(_pod("p", [oom])) == [("app", "OOMKilled", 137)]
    crashed = {"name": "app", "state": {"terminated": {"reason": "Error", "exitCode": 1}}}
    assert terminations(_pod("p", [crashed])) == [("app", "Error", 1)]
    done = {"name": "app", "state": {"terminated": {"reason": "Completed", "exitCode": 0}}}
    assert terminations(_pod("p", [done])) == []


def test_an_oom_kill_fails_the_test_and_other_exits_do_not():
    exits = {("gitlab", "migrations-x", "migrations"): ("OOMKilled", 137),
             ("gitlab", "webservice-y", "dependencies"): ("Error", 1)}
    [p] = compat.oom_problems(exits)
    assert p.startswith("gitlab/migrations-x container migrations was OOMKilled")


def test_log_keeper_keeps_logs_of_a_restarted_container_after_its_pod_is_gone(tmp_path, monkeypatch):
    bbcluster = load_script("bbcluster")
    status = {"name": "app", "restartCount": 1, "state": {"running": {}},
              "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}}}
    pods = {"items": [_pod("migrations-x", [status])]}

    def kubectl(*args, check=True):
        if args[:2] == ("get", "pod"):
            return json.dumps(pods)
        if args[0] == "logs":
            return "previous run\n" if "--previous" in args else "current run\n"
        return ""
    monkeypatch.setattr(bbcluster, "kubectl", kubectl)
    keeper = bbcluster.PodLogKeeper(lambda: ["gitlab"], str(tmp_path))
    keeper.snapshot()
    pods["items"] = []          # Flux uninstalled the release: nothing left to read
    keeper.snapshot()
    logs = tmp_path / "logs" / "gitlab"
    assert (logs / "migrations-x.app.log").read_text() == "current run\n"
    assert (logs / "migrations-x.app.previous.log").read_text() == "previous run\n"
    assert keeper.exits == {("gitlab", "migrations-x", "app"): ("OOMKilled", 137)}
    assert "gitlab/migrations-x app: OOMKilled (exit 137)" in (tmp_path / "exits.txt").read_text()


def test_progress_deadline_keeps_the_overlays_post_renderers(tmp_path):
    import os
    import subprocess
    pins = {"kustomize": {"images": [{"name": "org/gitlab-webservice", "digest": "sha256:aa"}]}}
    fips_pins = {"kustomize": {"images": [{"name": "org/gitlab-webservice-fips", "digest": "sha256:bb"}]}}
    (tmp_path / "overlays").mkdir()
    (tmp_path / "overlays" / "values-chainguard.yaml").write_text(
        yaml.safe_dump({"addons": {"gitlab": {"postRenderers": [pins]}}}))
    (tmp_path / "overlays" / "values-chainguard-fips.yaml").write_text(
        yaml.safe_dump({"addons": {"gitlab": {"postRenderers": [fips_pins]}}}))
    script = os.path.join(os.path.dirname(__file__), "..", "compat", "support", "progress-deadline.py")
    for fips, expect in (("", pins), ("1", fips_pins)):
        subprocess.run([sys.executable, script, "addons.gitlab", "2400"], check=True, capture_output=True,
                       env=dict(os.environ, COMPAT_OUT=str(tmp_path), COMPAT_FIPS=fips))
        out = yaml.safe_load((tmp_path / "site-gitlab-deadline.yaml").read_text())
        first, patch = out["addons"]["gitlab"]["postRenderers"]
        assert first == expect     # Helm replaces lists: the digest pins must stay
        [p] = patch["kustomize"]["patches"]
        assert p["target"] == {"kind": "Deployment"}
        assert yaml.safe_load(p["patch"]) == [{"op": "add", "path": "/spec/progressDeadlineSeconds", "value": 2400}]


def test_no_replicas_keeps_the_overlays_post_renderers(tmp_path):
    import os
    import subprocess
    pins = {"kustomize": {"images": [{"name": "org/mysql", "digest": "sha256:aa"}]}}
    fips_pins = {"kustomize": {"images": [{"name": "org/mysql-fips", "digest": "sha256:bb"}]}}
    (tmp_path / "overlays").mkdir()
    (tmp_path / "overlays" / "values-chainguard.yaml").write_text(
        yaml.safe_dump({"packages": {"fortify": {"postRenderers": [pins]}}}))
    (tmp_path / "overlays" / "values-chainguard-fips.yaml").write_text(
        yaml.safe_dump({"packages": {"fortify": {"postRenderers": [fips_pins]}}}))
    script = os.path.join(os.path.dirname(__file__), "..", "compat", "support", "no-replicas.py")
    for fips, expect in (("", pins), ("1", fips_pins)):
        subprocess.run([sys.executable, script, "packages.fortify", "StatefulSet", "fortify-ssc-webapp"], check=True,
                       capture_output=True, env=dict(os.environ, COMPAT_OUT=str(tmp_path), COMPAT_FIPS=fips))
        out = yaml.safe_load((tmp_path / "site-fortify-no-replicas.yaml").read_text())
        first, patch = out["packages"]["fortify"]["postRenderers"]
        assert first == expect     # Helm replaces lists: the digest pins must stay
        [p] = patch["kustomize"]["patches"]
        assert p["target"] == {"kind": "StatefulSet", "name": "fortify-ssc-webapp"}
        assert yaml.safe_load(p["patch"]) == [{"op": "replace", "path": "/spec/replicas", "value": 0}]


FAKE_KUBECTL = r'''#!/bin/sh
# kubectl for vault-upstream-init.sh: one sealed Vault pod, unsealed by three keys.
echo "$*" >> "$FAKE/argv"
case "$*" in
  *"get pod"*) echo vault-vault-0 ;;
  *"create secret"*) echo "secret/vault-token created" ;;
  *"vault status -format=json"*) echo '{"initialized": false}'; exit 2 ;;
  *"vault status"*) [ "$(wc -l < "$FAKE/unsealed" 2>/dev/null || echo 0)" -ge 3 ] || exit 2 ;;
  *"vault operator init"*)
    for i in 1 2 3 4 5; do echo "Unseal Key $i: a2V5LSRp$i"; done
    echo; echo "Initial Root Token: hvs.root" ;;
  *"exec -i"*"sh -c"*)
    # The pod's sh gets the key on stdin; the command line names no key.
    read -r k; echo "$k" >> "$FAKE/unsealed" ;;
  *) echo "unexpected kubectl $*" >&2; exit 9 ;;
esac
'''


def test_vault_upstream_init_unseals_with_keys_on_stdin_never_on_a_command_line(tmp_path):
    # PR #281's first run: `vault operator unseal -` sent "-" as the key ("'key' must be a
    # valid hex or base64 string"). The keys must reach vault, and only through stdin.
    import os
    import subprocess
    from conftest import require_bash
    bash = require_bash()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "kubectl").write_text(FAKE_KUBECTL, newline="\n")
    (bin_dir / "kubectl").chmod(0o755)
    script = os.path.join(os.path.dirname(__file__), "..", "compat", "support", "vault-upstream-init.sh")
    env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", FAKE=str(tmp_path))
    p = subprocess.run([bash, script, "run"], capture_output=True, text=True, env=env, timeout=60)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "Vault initialised and unsealed" in p.stdout
    assert (tmp_path / "unsealed").read_text().split() == ["a2V5LSRp1", "a2V5LSRp2", "a2V5LSRp3"]
    argv = (tmp_path / "argv").read_text()
    assert "create secret generic vault-token" in argv
    assert "a2V5LSRp" not in argv and "hvs.root" not in argv and "unseal -" not in argv
    assert "a2V5LSRp" not in p.stdout + p.stderr and "hvs.root" not in p.stdout + p.stderr


def _watch(tmp_path, monkeypatch, pods, jobs=(), logs=None, clock=None):
    """A PodLogKeeper over fake kubectl output: `pods` and `jobs` for namespace ns, `logs`
    {(pod, container, previous): text}."""
    bbcluster = load_script("bbcluster")
    logs = logs or {}

    def kubectl(*args, check=True):
        if args[:2] == ("get", "pod"):
            return json.dumps({"items": pods})
        if args[:2] == ("get", "job"):
            return json.dumps({"items": list(jobs)})
        if args[0] == "logs":
            return logs.get((args[3], args[5], "--previous" in args), "")
        return ""
    monkeypatch.setattr(bbcluster, "kubectl", kubectl)
    return bbcluster.PodLogKeeper(lambda: ["ns"], str(tmp_path), clock=clock or (lambda: 0))


def test_live_prints_each_containers_first_error_line_once(tmp_path, monkeypatch, capsys):
    running = {"name": "app", "state": {"running": {}}}
    keeper = _watch(tmp_path, monkeypatch, [_pod("web-1", [running])],
                    logs={("web-1", "app", False): "starting\npanic: runtime error\npanic: again\n"})
    keeper.snapshot()
    keeper.snapshot()
    out = capsys.readouterr().out
    assert out.count(" LIVE ") == 1
    assert "LIVE ns/web-1 app: panic: runtime error" in out
    assert keeper.abort_reasons() == []      # one error line alone doesn't stop the test


def test_crash_looping_on_an_error_stops_the_test_but_a_waiting_init_container_does_not(tmp_path, monkeypatch):
    def crashing(restarts, log):
        s = {"name": "app", "restartCount": restarts, "state": {"waiting": {"reason": "CrashLoopBackOff"}},
             "lastState": {"terminated": {"reason": "Error", "exitCode": 1}}}
        return _pod("migrations-x", [s]), {("migrations-x", "app", True): log}
    # Harbor's jobservice panics 3 times while core starts, then runs: not a stop.
    pod, logs = crashing(5, "panic: failed to load configuration\n")
    keeper = _watch(tmp_path, monkeypatch, [pod], logs=logs)
    keeper.snapshot()
    assert keeper.abort_reasons() == []      # five restarts: it may still recover
    pod, logs = crashing(6, "ERROR: out of shared memory\nrake aborted!\n")
    keeper = _watch(tmp_path, monkeypatch, [pod], logs=logs)
    keeper.snapshot()
    [why] = keeper.abort_reasons()
    assert "ns/migrations-x container app restarted 6 times" in why and "out of shared memory" in why
    # GitLab's `dependencies` init container exits 1 until the migrations are done: no error line.
    pod, logs = crashing(9, "Checking database migrations are up-to-date\nWaiting for migrations\n")
    keeper = _watch(tmp_path, monkeypatch, [pod], logs=logs)
    keeper.snapshot()
    assert keeper.abort_reasons() == []


def test_oom_kill_and_failed_job_stop_the_test(tmp_path, monkeypatch):
    oom = {"name": "app", "restartCount": 1, "state": {"running": {}},
           "lastState": {"terminated": {"reason": "OOMKilled", "exitCode": 137}}}
    failed = {"metadata": {"name": "migrations-x"},
              "status": {"conditions": [{"type": "Failed", "status": "True", "reason": "BackoffLimitExceeded",
                                         "message": "Job has reached the specified backoff limit"}]}}
    keeper = _watch(tmp_path, monkeypatch, [_pod("web-1", [oom])], jobs=[failed])
    keeper.snapshot()
    reasons = keeper.abort_reasons()
    assert "ns/web-1 container app was OOMKilled" in reasons
    assert any(r.startswith("Job ns/migrations-x failed: BackoffLimitExceeded") for r in reasons)


def test_an_image_that_cant_be_pulled_stops_the_test_after_five_minutes(tmp_path, monkeypatch):
    now = [1000]
    stuck = {"name": "app", "state": {"waiting": {"reason": "ImagePullBackOff", "message": "not found"}}}
    keeper = _watch(tmp_path, monkeypatch, [_pod("web-1", [stuck])], clock=lambda: now[0])
    keeper.snapshot()
    now[0] += 299
    keeper.snapshot()
    assert keeper.abort_reasons() == []      # a slow pull may still finish
    now[0] += 1
    keeper.snapshot()
    [why] = keeper.abort_reasons()
    assert why.startswith("ns/web-1 container app: ImagePullBackOff for 300s")


def test_wait_ready_ends_as_soon_as_the_watcher_has_a_reason(monkeypatch):
    bbcluster = load_script("bbcluster")
    monkeypatch.setattr(bbcluster, "kubectl", lambda *a, **k: json.dumps({"items": []}))
    monkeypatch.setattr(bbcluster.time, "sleep", lambda s: (_ for _ in ()).throw(AssertionError("waited")))
    ok, problems = bbcluster.wait_ready(["ns"], 3600, abort=lambda: ["ns/web-1 container app was OOMKilled"])
    assert not ok and problems == ["stopped early: ns/web-1 container app was OOMKilled"]


def test_an_iron_bank_image_without_an_iron_bank_login_does_not_stop_the_test(tmp_path, monkeypatch):
    bbcluster = load_script("bbcluster")
    now = [0]
    stuck = {"name": "app", "state": {"waiting": {"reason": "ImagePullBackOff", "message": "401"}}}
    pod = _pod("gitlab-upgrade-check-x", [stuck])
    pod["spec"]["containers"][0]["image"] = "registry1.dso.mil/ironbank/redhat/ubi/ubi9:9.8"
    monkeypatch.setattr(bbcluster, "kubectl", lambda *a, **k: json.dumps({"items": [pod]}) if a[:2] == ("get", "pod")
                        else json.dumps({"items": []}) if a[:2] == ("get", "job") else "")
    keeper = bbcluster.PodLogKeeper(lambda: ["ns"], str(tmp_path), clock=lambda: now[0],
                                    unpullable=lambda image: image.startswith("registry1.dso.mil/"))
    keeper.snapshot()
    now[0] += 600
    keeper.snapshot()
    assert keeper.abort_reasons() == []


def _counting_watch(tmp_path, monkeypatch, pods, logs):
    """_watch, plus the list of `kubectl logs` calls: (pod, container, previous)."""
    keeper = _watch(tmp_path, monkeypatch, pods, logs=logs)
    module = keeper.snapshot.__func__.__globals__     # the bbcluster copy _watch loaded
    calls, fake = [], module["kubectl"]

    def kubectl(*args, check=True):
        if args[0] == "logs":
            calls.append((args[3], args[5], "--previous" in args))
        return fake(*args, check=check)
    monkeypatch.setitem(module, "kubectl", kubectl)
    return keeper, calls


def test_logs_are_read_only_when_they_can_have_changed(tmp_path, monkeypatch):
    running = {"name": "app", "state": {"running": {}}}
    pulling = {"name": "app", "state": {"waiting": {"reason": "ContainerCreating"}}}
    done = {"name": "app", "containerID": "containerd://d1", "state": {"terminated": {
        "reason": "Completed", "exitCode": 0, "containerID": "containerd://d1"}}}
    restarted = {"name": "app", "restartCount": 2, "state": {"running": {}},
                 "lastState": {"terminated": {"reason": "Error", "exitCode": 1, "containerID": "containerd://r2"}}}
    pods = [_pod("web", [running]), _pod("new", [pulling]), _pod("job", [done]), _pod("crash", [restarted])]
    logs = {("web", "app", False): "serving\n", ("job", "app", False): "migrated\n",
            ("crash", "app", False): "up again\n", ("crash", "app", True): "panic: no database\n"}
    keeper, calls = _counting_watch(tmp_path, monkeypatch, pods, logs)
    keeper.snapshot()
    assert sorted(calls) == [("crash", "app", False), ("crash", "app", True), ("job", "app", False),
                             ("web", "app", False)]          # nothing for a container that never ran
    calls.clear()
    keeper.snapshot()
    assert sorted(calls) == [("crash", "app", False), ("web", "app", False)]   # only running ones again
    # Another restart: its previous run is read once; a re-run job (new container ID) once.
    restarted.update(restartCount=3, lastState={"terminated": {"reason": "Error", "exitCode": 1,
                                                               "containerID": "containerd://r3"}})
    done["state"]["terminated"]["containerID"] = "containerd://d2"
    logs[("crash", "app", True)] = "panic: still no database\n"
    calls.clear()
    keeper.snapshot()
    assert sorted(calls) == [("crash", "app", False), ("crash", "app", True), ("job", "app", False),
                             ("web", "app", False)]
    saved = tmp_path / "logs" / "ns"
    assert (saved / "crash.app.previous.log").read_text() == "panic: still no database\n"
    assert (saved / "job.app.log").read_text() == "migrated\n" and not (saved / "new.app.log").exists()


def test_a_crash_loop_still_stops_the_test_when_its_previous_log_is_not_read_again(tmp_path, monkeypatch):
    s = {"name": "app", "restartCount": 6, "state": {"waiting": {"reason": "CrashLoopBackOff"}},
         "lastState": {"terminated": {"reason": "Error", "exitCode": 1, "containerID": "containerd://c6"}}}
    keeper, calls = _counting_watch(tmp_path, monkeypatch, [_pod("x", [s])], {("x", "app", True): "FATAL: boom\n"})
    keeper.snapshot()
    keeper._abort.clear()
    keeper.snapshot()
    assert calls.count(("x", "app", True)) == 1
    assert ["ns/x container app restarted 6 times; its log: FATAL: boom"] == keeper.abort_reasons()


def test_an_empty_log_is_asked_for_again(tmp_path, monkeypatch):
    done = {"name": "app", "state": {"terminated": {"reason": "Completed", "exitCode": 0, "containerID": "c1"}}}
    logs = {("other", "app", False): ""}    # not empty: _watch would replace an empty dict
    keeper, calls = _counting_watch(tmp_path, monkeypatch, [_pod("job", [done])], logs)
    keeper.snapshot()
    logs[("job", "app", False)] = "done\n"
    keeper.snapshot()
    keeper.snapshot()
    assert calls == [("job", "app", False)] * 2
    assert (tmp_path / "logs" / "ns" / "job.app.log").read_text() == "done\n"


def test_wait_ends_with_the_source_lines_when_repo1_fails_too_long(monkeypatch):
    bbcluster = load_script("bbcluster")
    now = [0.0]
    line = "repo1.dso.mil: bigbang/mimir can't fetch (unable to clone)"
    monkeypatch.setattr(bbcluster.time, "time", lambda: now[0])
    monkeypatch.setattr(bbcluster.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(bbcluster, "source_problems", lambda nudge=False: [line])
    hr = {"metadata": {"name": "mimir"},
          "status": {"conditions": [{"type": "Ready", "status": "False", "reason": "", "message": "not ready"}]}}
    monkeypatch.setattr(bbcluster, "kubectl", lambda *a, **k: json.dumps({"items": [hr]}))
    ok, problems = bbcluster.wait_ready(["mimir"], 3600, source_patience=600)
    # compat.yml re-runs a test whose log has "PROBLEM: repo1.dso.mil: ... can't fetch".
    assert not ok and problems == [line]
    assert 600 <= now[0] < 900      # gave up after ~10 minutes, not at the 60-minute timeout


def test_without_patience_the_wait_runs_to_its_timeout(monkeypatch):
    bbcluster = load_script("bbcluster")
    now = [0.0]
    monkeypatch.setattr(bbcluster.time, "time", lambda: now[0])
    monkeypatch.setattr(bbcluster.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(bbcluster, "source_problems", lambda nudge=False: ["repo1.dso.mil: x/y can't fetch ()"])
    hr = {"metadata": {"name": "y"}, "status": {"conditions": [{"type": "Ready", "status": "False"}]}}
    monkeypatch.setattr(bbcluster, "kubectl", lambda *a, **k: json.dumps({"items": [hr]}))
    ok, problems = bbcluster.wait_ready(["y"], 1800)
    assert not ok and problems[0].startswith("timed out") and now[0] >= 1800


def test_the_release_to_upgrade_from_is_the_newest_not_at_head():
    ls = ("a1\trefs/tags/3.35.1-cg.9\n"
          "b2\trefs/tags/3.35.1-cg.10\n"
          "c3\trefs/tags/3.35.1-cg.11\n"
          "c4\trefs/tags/3.35.1-cg.11^{}\n"
          "d5\trefs/tags/not-a-release\n")
    # A pull request: the newest release is what sites run.
    assert compat.release_before(ls, "ff") == "3.35.1-cg.11"
    # main once cg.11 is tagged on it (an annotated tag's commit counts): the one before.
    assert compat.release_before(ls, "c4") == "3.35.1-cg.10"
    assert compat.release_before("", "ff") is None


def test_a_pod_left_on_the_old_releases_digest_is_stale(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    a, b, c = ("sha256:" + x * 64 for x in "abc")
    for d, text in ((old, f"digest: {a}\ndigest: {b}\n"), (new, f"digest: {a}\ndigest: {c}\n")):
        (d / "overlays").mkdir(parents=True)
        (d / "overlays" / "values.yaml").write_text(text)
    running = {f"cgr.dev/o/x:1@{a}", f"cgr.dev/o/y:1@{b}", f"cgr.dev/o/z:2@{c}"}
    stale, retired = compat.stale_images(running, [old / "overlays"], [new / "overlays"])
    assert stale == [f"cgr.dev/o/y:1@{b}"] and retired == 1


def test_test_values_turn_off_defaults_and_ambient_without_istiod():
    chart = {"networkPolicies": {"enabled": True}, "istio": {"ambient": {"enabled": True}},
             "packages": {"istiod": {"enabled": True}, "kyverno": {"enabled": True},
                          "headlamp": {"enabled": False}, "metricsServer": {"enabled": "auto"}}}
    v = compat.test_values(chart, ["kyverno", "headlamp"])
    assert v["packages"] == {"istiod": {"enabled": False}, "kyverno": {"enabled": True},
                             "metricsServer": {"enabled": False}, "headlamp": {"enabled": True}}
    assert v["istio"] == {"ambient": {"enabled": False}} and v["networkPolicies"] == {"enabled": False}
    assert "istio" not in compat.test_values(chart, ["istiod", "kiali"])   # Big Bang 4's default: ambient


def test_a_release_on_big_bang_3_installs_with_its_keys():
    # Big Bang 3 had `packages:` too, for custom packages; `addons:` is what marks it.
    old = {"kyverno": {"git": {"repo": "r"}, "enabled": True}, "networkPolicies": {"enabled": True},
           "addons": {"headlamp": {"git": {"repo": "r"}, "enabled": False}}, "packages": {}}
    v = compat.test_values(old, ["kyverno", "headlamp"])
    assert v["kyverno"] == {"enabled": True} and v["addons"] == {"headlamp": {"enabled": True}} and "istio" not in v
    legacy = compat.legacy_values({"domain": "d", "packages": {"kyvernoPolicies": {"values": {"x": 1}},
                                                               "headlamp": {"values": {"y": 2}}}},
                                  dict(old, kyvernoPolicies={"git": {"repo": "r"}}))
    assert legacy == {"domain": "d", "kyvernoPolicies": {"values": {"x": 1}}, "addons": {"headlamp": {"values": {"y": 2}}}}
    assert compat.legacy_values({"packages": {}}, {"packages": {}}) == {"packages": {}}


def test_upgrade_from_values_reach_only_the_starting_install_of_a_mapping_upgrade():
    # upgrade_from.values used to apply only to a release's starting install; an
    # upgrade_from.images test (vault-upgrade-upstream) needs them too.
    values = {"packages": {"vault": {"enabled": True, "values": {"upstream": {"server": {"postStart": ["sh"]}}}}}}
    frm = {"images": {"x": {"ref": "r", "tag": "t"}},
           "values": {"packages": {"vault": {"values": {"upstream": {"server": {"postStart": []}}}}}}}
    first = compat.starting_values(values, frm)
    assert first["packages"]["vault"] == {"enabled": True, "values": {"upstream": {"server": {"postStart": []}}}}
    assert values["packages"]["vault"]["values"]["upstream"]["server"]["postStart"] == ["sh"]   # the upgrade's
    assert compat.starting_values(values, {"images": {}}) == values


def test_a_helmrelease_counts_as_ready_only_once_flux_observed_its_generation(monkeypatch):
    """After `helm upgrade` of Big Bang, a HelmRelease's Ready still describes its previous
    spec until Flux reconciles: waiting on it then ended at once, before the new pods."""
    bbcluster = load_script("bbcluster")
    now = [0.0]
    monkeypatch.setattr(bbcluster.time, "time", lambda: now[0])
    monkeypatch.setattr(bbcluster.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(bbcluster, "source_problems", lambda nudge=False: [])
    ready = {"type": "Ready", "status": "True", "reason": "UpgradeSucceeded", "message": ""}

    def kubectl(*a, **k):
        if a[:2] == ("get", "helmrelease"):
            seen = 1 if now[0] < 100 else 2          # Flux catches up after ~100 s
            hr = {"metadata": {"name": "grafana", "generation": 2},
                  "status": {"observedGeneration": seen, "conditions": [ready]}}
            return json.dumps({"items": [hr]})
        return json.dumps({"items": []})              # no pods to wait for
    monkeypatch.setattr(bbcluster, "kubectl", kubectl)
    ok, problems = bbcluster.wait_ready(["monitoring"], 3600)
    assert ok and problems == []
    assert now[0] >= 100     # waited for Flux instead of trusting the stale Ready


def test_a_release_upgrades_starting_install_takes_the_releases_overlay_files(tmp_path):
    out, release = tmp_path / "out", tmp_path / "release"
    (release / "overlays").mkdir(parents=True)
    (release / "overlays" / "values-object-storage.yaml").write_text("x: 1\n")
    f = "$COMPAT_OUT/overlays/values-object-storage.yaml"
    assert compat.values_file(f, str(out), str(release)) == os.path.join(str(release), "overlays/values-object-storage.yaml")
    # The upgrade (overlays = this tree's output) and files `setup` wrote: $COMPAT_OUT's.
    assert compat.values_file(f, str(out), str(out)) == f"{out}/overlays/values-object-storage.yaml"
    assert compat.values_file("$COMPAT_OUT/site-mattermost.yaml", str(out), str(release)) == f"{out}/site-mattermost.yaml"
    # A release without the file: this tree's.
    assert compat.values_file("$COMPAT_OUT/overlays/new.yaml", str(out), str(release)) == f"{out}/overlays/new.yaml"


def test_installer_release_starts_from_an_older_big_bang_or_the_release_before():
    tags = ["4.1.0-cg.20", "4.1.0-cg.19", "4.0.0-cg.29", "4.0.0-cg.28"]
    assert compat.release_pair(tags, "previous-bigbang") == ("4.0.0-cg.29", "4.1.0-cg.20")
    assert compat.release_pair(tags, "previous") == ("4.1.0-cg.19", "4.1.0-cg.20")
    with pytest.raises(SystemExit):
        compat.release_pair(tags[:2], "previous-bigbang")
    with pytest.raises(SystemExit):
        compat.release_pair(tags, "oldest")


def test_release_before_can_start_from_an_older_big_bang():
    ls = "\n".join(["aa\trefs/tags/4.1.0-cg.3", "bb\trefs/tags/4.1.0-cg.2", "cc\trefs/tags/4.0.0-cg.29",
                    "dd\trefs/tags/4.0.0-cg.9", "ee\trefs/tags/v1"])
    assert compat.release_before(ls, "ff") == "4.1.0-cg.3"
    assert compat.release_before(ls, "ff", older_than="4.1.0") == "4.0.0-cg.29"
    assert compat.release_before(ls, "ff", older_than="4.0.0") is None


def test_oldest_supported_starts_two_released_minors_back():
    ls = "\n".join(["aa\trefs/tags/4.1.1-cg.19", "ab\trefs/tags/4.1.0-cg.4", "bb\trefs/tags/4.0.0-cg.29",
                    "cc\trefs/tags/3.35.1-cg.62", "cd\trefs/tags/3.35.0-cg.70", "dd\trefs/tags/3.34.0-cg.5",
                    "ee\trefs/tags/v1"])
    # 4.1 -> 4.0 (N-1) -> 3.35 (N-2): across the major, by the minors this repo released;
    # the newest release of that minor, by patch then revision (3.35.1-cg.62, not 3.35.0-cg.70).
    assert compat.oldest_supported(ls, "ff", "4.1.1") == "3.35.1-cg.62"
    assert compat.oldest_supported(ls, "ff", "4.2.0") == "4.0.0-cg.29"
    assert compat.oldest_supported(ls, "ff", "release-4.2.0") == "4.0.0-cg.29"   # a preview ref
    assert compat.oldest_supported(ls, "ff", "3.35.1") is None                   # only 3.34 is older
    assert compat.release_start("oldest-supported", ls, "ff", "4.1.1") == "3.35.1-cg.62"
    assert compat.release_start("previous", ls, "aa", "4.1.1") == "4.1.0-cg.4"   # this tree's own tag left out
    assert compat.release_start("previous-bigbang", ls, "ff", "4.1.1") == "4.1.0-cg.4"   # an older patch counts
    # A pinned tag: that release, if it exists.
    assert compat.release_start("3.34.0-cg.5", ls, "ff", "4.1.1") == "3.34.0-cg.5"
    assert compat.release_start("3.34.0-cg.6", ls, "ff", "4.1.1") is None
    with pytest.raises(SystemExit):
        compat.release_start("oldest", ls, "ff", "4.1.1")


def test_a_test_command_that_hangs_fails_with_a_timeout_not_the_job_limit():
    import time
    started = time.monotonic()
    p = compat.shell(f'"{sys.executable}" -c "import time; time.sleep(60)"', dict(os.environ),
                     capture=True, timeout=1)
    assert p.returncode == 124
    assert "timed out after 1 s" in p.stderr
    assert time.monotonic() - started < 30


def test_a_command_that_finishes_keeps_its_output_and_exit_code():
    p = compat.shell(f'"{sys.executable}" -c "print(42); raise SystemExit(3)"', dict(os.environ), capture=True)
    assert p.returncode == 3 and p.stdout.strip() == "42"


@pytest.mark.skipif(os.name != "posix", reason="process groups")
def test_a_timeout_kills_what_the_command_started_too():
    import time
    started = time.monotonic()
    # The grandchild holds stdout open; killing only the shell would leave communicate() waiting.
    p = compat.shell("sleep 60 & wait", dict(os.environ), capture=True, timeout=1)
    assert p.returncode == 124 and time.monotonic() - started < 30


def _flux(root, ref):
    for name in ("flux", "flux-fips"):
        (root / name).mkdir(parents=True)
        (root / name / "kustomization.yaml").write_text(yaml.safe_dump({
            "kind": "Kustomization", "images": [{"name": "a", "digest": "sha256:" + "a" * 64}],
            "resources": [f"{compat.BIGBANG_GIT}//base/flux?ref={ref}", "https://example.com/other.yaml"]}))


def test_flux_comes_from_the_big_bang_clone_not_repo1(tmp_path):
    (tmp_path / "bigbang" / "base" / "flux").mkdir(parents=True)
    _flux(tmp_path / "out", "4.2.0")
    compat.local_flux(str(tmp_path / "out"), str(tmp_path / "bigbang"))
    for name in ("flux", "flux-fips"):
        k = yaml.safe_load((tmp_path / "out" / name / "kustomization.yaml").read_text())
        assert k["resources"] == ["../../bigbang/base/flux", "https://example.com/other.yaml"]
        assert k["images"][0]["digest"] == "sha256:" + "a" * 64


def test_flux_stays_on_repo1_when_the_clone_lacks_it(tmp_path):
    _flux(tmp_path / "out", "4.2.0")
    compat.local_flux(str(tmp_path / "out"), str(tmp_path / "bigbang"))
    k = yaml.safe_load((tmp_path / "out" / "flux" / "kustomization.yaml").read_text())
    assert k["resources"][0] == f"{compat.BIGBANG_GIT}//base/flux?ref=4.2.0"
