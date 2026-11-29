# Security report

| Mode | Images | NeuVector C/H | Open C/H | grype C/H | Trivy C/H | KEV | Signed | SBOM |
|---|---|---|---|---|---|---|---|---|
| standard | 40 | 0/36 | 0/0 | 0/0 | 0/0 | 0 | 40/40 | 40/40 |
| standard (optional, not deployed) | 85 | 17/193 | 19/222 | 19/190 | 0/9 | 0 | 85/85 | 85/85 |
| fips | 40 | 0/43 | 0/0 | 0/0 | 0/0 | 0 | 40/40 | 40/40 |
| fips (optional, not deployed) | 85 | 17/205 | 19/222 | 19/190 | 0/9 | 0 | 85/85 | 85/85 |

Scanned 2026-11-29 (rke2.yml run 46298654893). Open C/H: after Chainguard's advisories. The full report:
[security-report.pdf](security-report.pdf). Rebuilt weekly by rke2.yml; [testing.md](testing.md#neuvectors-scan-of-every-deployed-image) explains it.
