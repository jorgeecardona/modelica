---
title: There is no dual active bridge example
status: done
area: sim
owner: null
filed: 2026-12-29
fixed_in: c770c66
needs:
  - MO-10
kind: story
scope: M
verify: test
---

## Measured
No model in `examples/` is a dual active bridge. A transformer with losses heating its iron exists (need MO-3, commit 02d2882).

## Done
A shipped example has two H-bridges, a high-frequency transformer with leakage inductance, phase-shift control, and copper and core losses heating a thermal mass. A test simulates it on the engine and checks:

- The transferred power against the ideal formula `P = V1 * V2 * d * (1 - d) / (2 * f * L)` (turns ratio 1, `d` = phase shift / pi), within a stated error, at two or more values of `d`.
- The energy balance: input = output + stored + heat.

The docs show the voltage and current waveforms. A second variant with dead time or switch losses is welcome but not required.