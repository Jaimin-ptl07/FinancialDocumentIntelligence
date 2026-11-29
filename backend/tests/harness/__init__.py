"""The fault-injection harness shared by Epic #15 (pipeline reliability) and
S10 (#39, the agent system's failure matrix, design §13.4).

* `faults` -- the faults themselves: a model that fails the way Azure does
  (behind the real model-call policy), a TCP proxy that takes Postgres down
  and brings it back, a store that is unreachable, a vector store that is.
* `plugin` -- the `scenario` fixture (loaded from tests/conftest.py): each
  harness test records the matrix row it proves, what was expected, what
  happened and the recovery time; `pytest -m harness --harness-report
  out.json` writes them, and scripts/failure_matrix.py renders the table
  and the before/after comparison #15 asks for.

A scenario asserts what an Invitee and an operator observe -- run status,
published content, events -- never internal retries.
"""
