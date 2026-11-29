"""bb-fleet.py: one line per site from bb-install.py status."""
import subprocess

from conftest import load_script

fleet = load_script("bb-fleet")

HEALTHY = "==> HelmReleases (3)\n  OK   bigbang\n\nHEALTHY: 3/3 HelmReleases ready\n"


def test_a_healthy_current_site_is_ok():
    assert fleet.summarize(HEALTHY, 0) == ("OK", ["HEALTHY: 3/3 HelmReleases ready"])


def test_a_site_with_a_newer_release_is_behind_and_keeps_the_command():
    out = "2 newer releases; latest 4.2.0-cg.1: bb-install.py upgrade --to 4.2.0-cg.1\n" + HEALTHY
    state, notes = fleet.summarize(out, 0)
    assert state == "BEHIND"
    assert notes == ["2 newer releases; latest 4.2.0-cg.1: bb-install.py upgrade --to 4.2.0-cg.1"]


def test_an_audit_only_signature_policy_is_flagged():
    out = "image signatures are only audited: Pods with unsigned images still run\n" + HEALTHY
    assert fleet.summarize(out, 0)[0] == "BEHIND"


def test_a_signature_policy_that_is_not_ready_needs_attention():
    out = ("PROBLEM: signature policy not ready: no status\n"
           "\nNOT HEALTHY: 3/3 HelmReleases ready\n")
    state, notes = fleet.summarize(out, 1)
    assert state == "ATTENTION"
    assert notes == ["NOT HEALTHY: 3/3 HelmReleases ready", "PROBLEM: signature policy not ready: no status"]


def test_status_that_never_reached_a_verdict_is_unreachable():
    out = "Unable to connect to the server: dial tcp 10.0.0.1:6443: i/o timeout\n"
    assert fleet.summarize(out, 1) == ("UNREACHABLE", [out.strip()])


def test_a_hung_cluster_is_unreachable_not_a_hang(monkeypatch):
    monkeypatch.setattr(fleet, "minified", lambda ctx, kc: "apiVersion: v1\n")

    def hang(*a, **k):
        raise subprocess.TimeoutExpired(a[0], k["timeout"])
    monkeypatch.setattr(fleet.subprocess, "run", hang)
    state, notes, _ = fleet.check("ship", None, 7)
    assert state == "UNREACHABLE" and notes == ["status didn't finish in 7 s"]


def test_each_site_gets_only_its_own_kubeconfig(monkeypatch):
    seen = []
    monkeypatch.setattr(fleet, "contexts", lambda kc: ["ship", "shore"])
    monkeypatch.setattr(fleet, "minified", lambda ctx, kc: f"current-context: {ctx}\n")

    def run(cmd, env, **k):
        seen.append(open(env["KUBECONFIG"], encoding="utf-8").read())
        return subprocess.CompletedProcess(cmd, 0, HEALTHY, "")
    monkeypatch.setattr(fleet.subprocess, "run", run)
    assert fleet.main([]) == 0
    assert seen == ["current-context: ship\n", "current-context: shore\n"]


def test_an_unknown_context_is_refused(monkeypatch):
    monkeypatch.setattr(fleet, "contexts", lambda kc: ["ship"])
    try:
        fleet.main(["--context", "ship,moon"])
    except SystemExit as e:
        assert "moon" in str(e)
    else:
        raise AssertionError("expected SystemExit")
