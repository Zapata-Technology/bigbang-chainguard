# Security report

| Mode | Images | NeuVector C/H | Open C/H | grype C/H | Trivy C/H | KEV | Signed | SBOM |
|---|---|---|---|---|---|---|---|---|
| standard | 40 | 0/36 | 0/175 | 0/172 | 0/45 | 0 | 40/40 | 40/40 |
| standard (optional, not deployed) | 85 | 17/187 | 63/1420 | 78/1369 | 0/392 | 0 | 85/85 | 85/85 |
| fips | 40 | 0/30 | 0/425 | 0/424 | 0/99 | 0 | 40/40 | 40/40 |
| fips (optional, not deployed) | 85 | 17/199 | 63/1754 | 78/1691 | 0/467 | 0 | 85/85 | 85/85 |

Scanned 2026-12-16 (rke2.yml run 49723556882). Open C/H: after Chainguard's advisories. The full report:
[security-report.pdf](security-report.pdf). Rebuilt weekly by rke2.yml; [testing.md](testing.md#neuvectors-scan-of-every-deployed-image) explains it.
