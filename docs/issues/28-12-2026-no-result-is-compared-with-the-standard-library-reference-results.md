---
title: No result is compared with the Standard Library reference results
status: done
area: verify
owner: null
filed: 2026-12-28
fixed_in: 5b24306
needs:
  - MO-5
kind: spike
scope: M
verify: probe
---

## Measured
`docs/ideas/coverage.md`: agreement is still unmeasured, there is no `omc`. A count of 89 simulating examples does not say that their values are right.

## Done
It is known where the reference results can be downloaded and under which licence. A script compares the simulating examples with them and reports how many agree within a stated tolerance.