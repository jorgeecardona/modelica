---
title: "6 electrical examples stop in Blocks.Continuous.TransferFunction: each, b[:] and vector()"
status: open
area: ir
owner: null
filed: 2026-12-29
needs:
  - MO-4
kind: story
scope: M
verify: probe
---

## Measured
2026-12-29, 5708eee, reach over Analog, Machines and PowerConverters of the Modelica Standard Library 4.1.0. 6 examples stop at flatten with "the binding of 'adaptor.filter[1].transferFunction[1].na': `size` asks for dimension 1 of a value with 0 dimension(s) at .../Modelica/Blocks/Continuous.mo:1142:23". One is `PowerConverters.Examples.ACAC.Dimmer_R`.

The source is `PowerConverters/ACDC/Control/Filter.mo:18`: `TransferFunction transferFunction[na](each final b={-1/(2*pi*fa),1}, each final a={+1/(2*pi*fa),1}, ...)`. Three constructs are missing, read in `src/modelica/ir/flatten.py`:

- `each`: the parser drops the keyword (`src/modelica/lang/parse.py`), so `_index_modification` gives element `k` of the array of components the scalar `b[k]` and not the whole array `b`.
- `parameter Real b[:]`: a dimension written `:` takes its size from the binding. `_array` evaluates each dimension as a number and refuses `:`.
- `parameter Real bb[:] = vector([zeros(max(0,na-nb),1);b])`: matrix concatenation and `vector()`.

2 more examples stop on a table with the same `[:]` cause: "the shape of 'kinematicPTP.q_begin' must be known" and "the shape of 'torqueTable.table' must be known".

## Done
The reach measurement shows none of these 8 stopping on these messages, and a test proves that `each b = {1, 2}` on an array of components gives every element the whole array.