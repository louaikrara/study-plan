# Lecture 01 — Graphs, Queues, and Shortest Paths

## Learning Outcomes
- LO1: Trace iterative BFS using a FIFO queue and record discovery order and parent pointers.
- LO2: Analyze time and space complexity of BFS on adjacency lists versus adjacency matrices.
- LO3: Compare sorting an array versus sorting a queue under descending-order constraints.
- LO4: Verify queue invariants and handle empty or disconnected graphs cleanly.

## Terminology
- fifo_queue: First-in, first-out structure used to process vertices level by level.
- discovery_order: Sequence in which vertices are first enqueued and marked visited.
- parent_pointer: Predecessor vertex stored when a neighbor is discovered.

## Queue Sorting and Representation (Emphasized)
- Required method: stable FIFO dequeue/enqueue simulation with explicit invariant check.
- Topic: TOP01 (Queue Manipulation and Sorting).
- Prerequisites: none.
- Worked example: Reverse-sort a 4-element queue `[3, 1, 4, 2]` using an auxiliary buffer to obtain `[4, 3, 2, 1]`.

## Iterative BFS Traversal (Emphasized)
- Required method: mark visited on enqueue, not on dequeue, to prevent duplicate pushes.
- Topic: TOP02 (Iterative Graph Traversal).
- Prerequisites: TOP01 (Queue Manipulation and Sorting).
- Unsolved example: Trace BFS from vertex `S` on a 5-vertex directed graph with a cycle.

## Complexity and Shortest Path Proof
- Required method: show each vertex is enqueued at most once and each edge scanned once (`O(V + E)`).
- Topic: TOP03 (BFS Complexity and Shortest Paths).
- Prerequisites: TOP02 (Iterative Graph Traversal).
- Convention: edge weights are unweighted (`1` per edge); indices are 0-based (instructor convention).

## Out of Scope / Excluded
- Excluded: Bellman-Ford negative-weight cycle detection (legacy 2020 syllabus only).
- Excluded: Network flow / Ford-Fulkerson (deferred to a separate course).

## Uncertainty
- No past assessments are supplied in the no-exam control; emphasis reflects lecture objectives and TD/TP deliverables only.
