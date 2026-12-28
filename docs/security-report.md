# Security report

| Mode | Images | NeuVector C/H | Open C/H | grype C/H | Trivy C/H | KEV | Signed | SBOM |
|---|---|---|---|---|---|---|---|---|
| standard | 40 | 0/36 | 0/680 | 0/695 | 0/282 | 0 | 40/40 | 40/40 |
| standard (optional, not deployed) | 85 | 17/187 | 223/3463 | 223/3434 | 2/1279 | 0 | 85/85 | 85/85 |
| fips | 40 | 0/30 | 0/987 | 0/993 | 0/395 | 0 | 40/40 | 40/40 |
| fips (optional, not deployed) | 85 | 17/199 | 223/3989 | 223/3964 | 2/1636 | 0 | 85/85 | 85/85 |

Scanned 2026-12-28 (rke2.yml run 52099278763). Open C/H: after Chainguard's advisories. The full report:
[security-report.pdf](security-report.pdf). Rebuilt weekly by rke2.yml; [testing.md](testing.md#neuvectors-scan-of-every-deployed-image) explains it.
