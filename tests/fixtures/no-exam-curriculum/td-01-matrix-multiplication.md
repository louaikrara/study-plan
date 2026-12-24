# TD 01 — Matrix Multiplication Exercises

## Exercise 1: Dimension Compatibility Checks
- Topic: TOP01
- Method: shape-check before multiply
- Determine which pairs `(m x k, p x n)` can be multiplied and state the output shape: `(2 x 3, 3 x 4)`, `(3 x 2, 3 x 2)`, `(1 x 4, 4 x 1)`.
- Worked: No (unsolved).

## Exercise 2: Hand Calculation of 2x3 by 3x2 Product
- Topic: TOP02
- Method: row-by-column dot product
- Compute `A B` by hand for `A = [[2, 0, -1], [1, 3, 2]]` and `B = [[1, 4], [-2, 0], [3, -1]]`.
- Worked: No (unsolved).

## Exercise 3: Second Hand Calculation and Entry Verification
- Topic: TOP02
- Method: row-by-column dot product
- Repeat the row-by-column dot product on `C = [[1, 2], [3, 4]]` and `D = [[0, 1], [1, 0]]`, then compute `D C` to check commutativity.
- Worked: No (unsolved).

## Exercise 4: Non-Commutativity Explanation
- Topic: TOP03
- Method: counterexample construction for non-commutativity
- Explain using Exercise 3 why `C D != D C` even when both products have the same output shape.
- Worked: No (unsolved).

## Supplied Rubric Note
- Hand calculation exercises award clarity for stating input shapes, showing intermediate dot products, and labeling the output shape.
