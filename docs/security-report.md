# Security report

| Mode | Images | NeuVector C/H | Open C/H | grype C/H | Trivy C/H | KEV | Signed | SBOM |
|---|---|---|---|---|---|---|---|---|
| standard | 40 | 0/36 | 0/579 | 0/594 | 0/208 | 0 | 40/40 | 40/40 |
| standard (optional, not deployed) | 85 | 17/187 | 150/2609 | 150/2572 | 0/1003 | 0 | 85/85 | 85/85 |
| fips | 40 | 0/30 | 0/875 | 0/881 | 0/273 | 0 | 40/40 | 40/40 |
| fips (optional, not deployed) | 85 | 17/199 | 150/3117 | 150/3084 | 0/1316 | 0 | 85/85 | 85/85 |

Scanned 2026-12-20 (rke2.yml run 50617151410). Open C/H: after Chainguard's advisories. The full report:
[security-report.pdf](security-report.pdf). Rebuilt weekly by rke2.yml; [testing.md](testing.md#neuvectors-scan-of-every-deployed-image) explains it.
