"""Phase 6: intelligent, uncertainty-aware, budget-constrained verification scheduling.

The backup scheduler in ``app.services.worker`` decides when backups are
*created*. This package decides which completed backups should be
*restored and tested*, within a verification budget, and drives the
selected ones through the existing Phase 3 verification path. The two never
share a policy or a table.

Module map:

* ``policy``          verification policy validation, defaults and storage
* ``candidates``      candidate discovery, eligibility and exclusion reasons
* ``cost_estimation`` estimated verification duration, with provenance
* ``scoring``         criticality, dependency, urgency and the utility formula
* ``algorithms``      the six strategies and budget-constrained selection
* ``explanations``    deterministic explanation templates
* ``planning``        plan generation and persistence
* ``execution``       plan lifecycle, dispatch and runtime budget accounting
* ``evaluation``      offline replay harness for Phase 7 experiments
* ``service``         shaping records for the API and CLI
* ``cli``             operator command line
"""
