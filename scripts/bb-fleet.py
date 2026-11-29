#!/usr/bin/env python3
"""Every site at once: run `bb-install.py status` against each cluster in your kubeconfig
and print one line per site, so a site that is behind, unhealthy or not enforcing image
signatures stands out. Changes nothing.

  python scripts/bb-fleet.py                       # every context in $KUBECONFIG / ~/.kube/config
  python scripts/bb-fleet.py --context ship,shore  # only these contexts
  python scripts/bb-fleet.py --kubeconfig a.yaml --kubeconfig b.yaml   # one file per site
  python scripts/bb-fleet.py --verbose             # each site's full status output too

Each site is checked with its own minified kubeconfig, so status never touches another
cluster and your current context is left alone. A site that doesn't answer in --timeout
seconds is UNREACHABLE.

Exit code: 0 every site healthy and on the latest release, 1 a site needs attention,
2 a site couldn't be checked.
"""
import argparse
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
STATUS = [sys.executable, os.path.join(HERE, "bb-install.py"), "status"]


def contexts(kubeconfig=None):
    """The context names in a kubeconfig (kubectl's own default when None)."""
    cmd = ["kubectl", "config", "get-contexts", "-o", "name"]
    env = {**os.environ, "KUBECONFIG": kubeconfig} if kubeconfig else None
    out = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    if out.returncode:
        raise SystemExit(f"kubectl config get-contexts: {out.stderr.strip() or 'failed'}")
    return [c for c in out.stdout.split() if c]


def minified(context, kubeconfig=None):
    """One context's kubeconfig, credentials inlined: what status runs with."""
    env = {**os.environ, "KUBECONFIG": kubeconfig} if kubeconfig else None
    out = subprocess.run(["kubectl", "config", "view", "--minify", "--flatten", "--context", context],
                         capture_output=True, text=True, env=env, check=False)
    if out.returncode:
        raise RuntimeError(out.stderr.strip() or "kubectl config view failed")
    return out.stdout


def summarize(output, returncode):
    """(state, what to do) from one site's status output. state is OK, BEHIND, ATTENTION
    or UNREACHABLE; the notes are status's own lines, so they keep its commands."""
    lines = [line.strip() for line in output.splitlines()]
    if not any(line.startswith(("HEALTHY", "NOT HEALTHY")) for line in lines):
        tail = next((line for line in reversed(lines) if line), "no output")
        return "UNREACHABLE", [tail[:200]]
    notes = [line for line in lines if line.startswith("PROBLEM:")
             or "newer release" in line or line.startswith("update available:")
             or line.startswith("image signatures are only audited")]
    verdict = next(line for line in lines if line.startswith(("HEALTHY", "NOT HEALTHY")))
    if returncode or verdict.startswith("NOT HEALTHY"):
        return "ATTENTION", [verdict] + notes
    if notes:
        return "BEHIND", notes
    return "OK", [verdict]


def check(context, kubeconfig, timeout):
    """Run status against one context; (state, notes, full output)."""
    try:
        config = minified(context, kubeconfig)
    except RuntimeError as e:
        return "UNREACHABLE", [str(e)[:200]], ""
    fd, path = tempfile.mkstemp(prefix="bb-fleet-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(config)
        try:
            run = subprocess.run(STATUS, capture_output=True, text=True, timeout=timeout,
                                 env={**os.environ, "KUBECONFIG": path}, check=False)
        except subprocess.TimeoutExpired:
            return "UNREACHABLE", [f"status didn't finish in {timeout} s"], ""
        output = run.stdout + run.stderr
        return (*summarize(output, run.returncode), output)
    finally:
        os.unlink(path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--context", help="comma-separated contexts (default: every context)")
    ap.add_argument("--kubeconfig", action="append", help="a kubeconfig file; repeat for several")
    ap.add_argument("--timeout", type=int, default=300, help="seconds per site (default 300)")
    ap.add_argument("--verbose", action="store_true", help="print each site's full status output")
    a = ap.parse_args(argv)

    wanted = [c.strip() for c in a.context.split(",") if c.strip()] if a.context else None
    sites = []
    for kc in a.kubeconfig or [None]:
        for ctx in contexts(kc):
            if wanted is None or ctx in wanted:
                sites.append((ctx, kc))
    if wanted:
        missing = sorted(set(wanted) - {c for c, _ in sites})
        if missing:
            raise SystemExit(f"no such context: {', '.join(missing)}")
    if not sites:
        raise SystemExit("no kubeconfig contexts: pass --kubeconfig or set KUBECONFIG")

    worst = 0
    for ctx, kc in sites:
        state, notes, output = check(ctx, kc, a.timeout)
        print(f"{state:11} {ctx}")
        for n in notes:
            print(f"            {n}")
        if a.verbose and output:
            print("\n".join("    | " + line for line in output.rstrip().splitlines()))
        worst = max(worst, {"OK": 0, "BEHIND": 1, "ATTENTION": 1, "UNREACHABLE": 2}[state])
    return worst


if __name__ == "__main__":
    sys.exit(main())
