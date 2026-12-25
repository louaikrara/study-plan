# Lecture 01 — Matrix Multiplication

## Learning Outcomes
- LO1: Verify dimension compatibility (`m x k` times `k x n`) before computing a matrix product.
- LO2: Compute a matrix product using the row-by-column dot product definition.
- LO3: Explain why matrix multiplication is generally non-commutative (`A B != B A`).
- LO4: Interpret a dimension mismatch error and identify the corrective shape condition.

## Terminology
- inner dimension match: Condition that the column count of `A` (`k`) equals the row count of `B` (`k`).
- row-by-column dot product: Scalar sum `sum_r A[i, r] * B[r, j]` defining entry `(i, j)` of `A B`.
- output shape: Resulting matrix size `(m, n)` when `A` is `(m, k)` and `B` is `(k, n)`.

## Dimension Compatibility (Emphasized)
- Required method: shape-check before multiply.
- Let `A` have shape `m x k` and `B` have shape `k x n`. The product `C = A B` is defined only when the inner dimensions match.
- Prerequisites: none (entry topic for linear algebra arrays).

## Matrix Product Definition (Emphasized)
- Prerequisites: TOP01 (Dimension Compatibility).
- Required method: row-by-column dot product.
- Worked example: Let `A = [[1, 2, 0], [3, -1, 4]]` (`2 x 3`) and `B = [[2, 1], [0, 3], [-1, 2]]` (`3 x 2`). Entry `(1, 1) = 1*2 + 2*0 + 0*(-1) = 2`, `(1, 2) = 1*1 + 2*3 + 0*2 = 7`, `(2, 1) = 3*2 + (-1)*0 + 4*(-1) = 2`, `(2, 2) = 3*1 + (-1)*3 + 4*2 = 8`. Result: `[[2, 7], [2, 8]]` (`2 x 2`).
- Unsolved example: Compute `B A` (`3 x 2` times `2 x 3`) and compare its shape and entries with `A B`.

## Algebraic Properties
- Prerequisites: TOP02 (Matrix Product Definition).
- Required method: counterexample construction for non-commutativity.
- Matrix multiplication is associative and distributive over addition, but generally not commutative.

## Out of Scope / Excluded
- Excluded: eigenvalues and eigenvectors (deferred to a later chapter).
- Excluded: matrix inversion via Gaussian elimination (not assessed in this unit).

## Uncertainty
- No past assessments are supplied; emphasis reflects lecture objectives and TD/TP demands only.
