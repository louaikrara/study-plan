# TP 01 — Implementing and Testing Matrix Multiplication

## Lab Overview
- Topic: TOP01, TOP02
- Deliverable: matrix_mul.py module and test report explaining a dimension mismatch.
- Preparation time: 10 min.

## Equipment
- Computer with Python 3.10+ interpreter and a text editor.

## Setup
- Create a clean lab folder and open an empty file named `matrix_mul.py`.
- Confirm the Python interpreter responds with version 3.10 or newer.

## Procedure
- Step 1: Implement `matrix_mul(a, b)` checking non-empty rectangular rows and inner dimension match.
- Step 2: Compute each output entry with the row-by-column dot product.
- Step 3: Run the lecture worked example (`2 x 3` by `3 x 2`) and compare against `[[2, 7], [2, 8]]`.
- Step 4: Run a deliberate dimension mismatch (`2 x 3` by `2 x 2`) and explain the raised `ValueError`.

## Expected Artifact
- Working `matrix_mul.py` module and a short written verification note covering the valid product and the mismatch test.

## Success Criteria
- Valid `2 x 3` by `3 x 2` input produces `[[2, 7], [2, 8]]` with output shape `2 x 2`.
- Dimension mismatch (`2 x 3` by `2 x 2`) raises a clear error explaining expected inner dimension match.
- Student can explain each row-by-column dot product entry without reading the reference code.

## Failure Modes
- Swapping outer and inner dimensions (`m != n` instead of `k != p`).
- Transposing indices (`B[j][r]` instead of `B[r][j]`), producing silently wrong entries on non-symmetric matrices.
- Failing to handle jagged rows or empty matrices cleanly.

## Substitutes
- Paper-trace substitute: When no computer is available, manually trace the loop indices and accumulator table on paper for both the valid product and the dimension mismatch, clearly marking runtime execution as an untested practical step.

## Cleanup
- Cleanup time: 5 min
- Remove temporary scratch output files and verify only the final `matrix_mul.py` and test note remain.
