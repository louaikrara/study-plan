# TP 01 — BFS Queue Implementation Lab

## Lab Overview
- Topic: TOP01, TOP02
- Deliverable: bfs_lab.py module and verification report covering cycle handling and disconnected components.
- Preparation time: 10 min.

## Equipment
- Computer with Python 3.10+ interpreter and a text editor.

## Setup
- Create a clean lab directory with an empty `bfs_lab.py` file.
- Verify Python 3.10+ is available.

## Procedure
- Step 1: Implement a FIFO queue wrapper supporting `enqueue`, `dequeue`, and `is_empty`.
- Step 2: Implement iterative `bfs(adj, start)` marking vertices visited at enqueue time.
- Step 3: Run on a cyclic graph and verify each vertex is emitted exactly once.
- Step 4: Run on a disconnected graph and confirm unreachable vertices stay absent from the distance map.

## Expected Artifact
- Working `bfs_lab.py` module and a short note showing queue state snapshots and test outcomes.

## Success Criteria
- Cyclic graph terminates with no duplicate vertex visits.
- Disconnected vertices are omitted (not assigned distance `0`).
- Complexity note matches `O(V + E)` using adjacency lists.

## Failure Modes
- Marking visited on dequeue instead of enqueue, causing duplicate pushes on diamond graphs.
- Using `list.pop(0)` silently in performance benchmarks instead of `collections.deque`.

## Substitutes
- Paper-trace substitute: When no computer is available, trace the queue table by hand on the cyclic and disconnected graphs and mark runtime testing as an untested practical step.

## Cleanup
- Cleanup time: 5 min
- Remove temporary scratch outputs and keep only `bfs_lab.py` and the verification note.
