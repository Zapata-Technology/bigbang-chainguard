# The briefing PDF

Part of the maintainer playbooks. The loop and the rules are in [AGENTS.md](../../AGENTS.md).

`docs/big-bang-on-chainguard-briefing.pdf` is a 19-slide deck. Nothing in this repo
generates it. Do not add reportlab or pypdf to `requirements.txt` or
`requirements-dev.txt`.

When you replace the file:

- Keep 19 slides. The README links it as 19 slides.
- The CVE numbers are the grype snapshot of 2026-11-02, 67 images. Iron Bank's
  bases alone are 840 High and 6,688 Medium. The Chainguard images, application
  included, are 31 High and 29 Medium. Label that scan with its date. Do not
  replace those numbers with the image map.
- Live Big Bang 4.2.0 counts stay in [version-differences.md](../version-differences.md)
  and [images.md](../images.md). Point at those files. Do not copy a count the
  nightly job regenerates into the deck as a new CVE total. `images.md` counts
  image names ("Stays on Iron Bank (17)"). `version-differences.md` counts
  image-and-tag rows (18 of those stay; Cypress is two tags).
- The running-cluster numbers on the supply-chain slide (13) are the security report of
  2026-11-29 (`rke2.yml` run 46298654893, docs/security-report.md): after Chainguard's
  advisories, 0 Critical and 0 High open in each mode's 40 default-package images, 0 on
  CISA's KEV list, 40 of 40 signed with a signed SBOM. Slides 10, 15 and 16 count the
  default packages' images from the same report (40). Label them with that date; refresh them only from a newer
  `security-report` artifact, and keep them apart from the 2026-11-02 grype cohort.
- The slide 13 tiles and the slide 19 source line were added to the existing PDF in place
  with PyMuPDF (2026-11-25), in the deck's fonts and colors; its generator is not here.
  The 2026-11-30 refresh to Big Bang 4.2.0 was done the same way: each stale line
  redacted (fill sampled from the slide, vector art kept) and rewritten at the same origin,
  font, size and color. Check every slide's render afterwards: nothing may cross a card.
- What the deck states as of 2026-11-30: Big Bang 4.2.0, newest release 4.2.0-cg.9; 114
  standard and 108 FIPS images (docs/required-images.md); 144 image-and-tag rows, 2 of them
  older than Iron Bank's (docs/version-differences.md); 52 runtime tests and 53 problems
  found (README); 1,000+ unit tests (`check.py`); every kind test passed in both modes on
  4.2.0 except `vault-upgrade` (no Registry1 login); RKE2 passed in both modes 2026-11-29;
  the FIPS-kernel VM passed Kyverno and Keycloak on 4.2.0, Grafana on 2026-11-22. A new
  Big Bang's pull request merges itself when green (slide 9).
- Chainguard's published SLSA Build L3 claim is about Chainguard's own builds.
  This repository writes a SLSA v1 predicate in the build job. It is not a
  SLSA Build L3 attestation.
- GitLab's liveness `failureThreshold` of 15 and the Deployment progress
  deadline of 2400 seconds come from `mapping.yaml` and are in the overlays now;
  Keycloak's images are pinned by digest through its charts' `image.digest` values.
  Do not run `bb-convert.py` offline, and do not hand-edit the overlays.
