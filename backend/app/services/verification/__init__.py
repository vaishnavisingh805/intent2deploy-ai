"""Independent verification of AI-generated code and AI-generated tests.

The problem this package exists to solve (Part 3): the same model can
write both an implementation and the tests for it, and those two can
agree with each other while both are wrong. A green suite is therefore
not evidence of correctness on its own.

Each module here produces one *independent* kind of evidence:

  testrun      real pytest execution, parsed per test case (not exit code only)
  diff_lines   which source lines this change actually touched
  coverage_map did a test execute the changed lines? (coverage.py)
  regression   BASELINE vs POST_CHANGE, so a regression is distinguishable
               from a failure that was already there
  quality      deterministic AST analysis of the generated tests themselves
  mutation     deliberately break the changed code; do the tests notice?
  acceptance   checkable criteria derived from the intent, traced to tests
  properties   property-based tests whose inputs are derived independently
               of the implementation
  gate         combines the above under an explicit, documented policy

Nothing in this package treats an LLM's own judgement as authoritative.
"""
