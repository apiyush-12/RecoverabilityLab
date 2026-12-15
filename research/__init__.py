"""RecoverabilityLab research dataset generation runner.

This package generates synthetic workloads, injects controlled faults into
disposable research resources, and drives the real Phase 2 backup engine and
Phase 3 verification worker through the control plane API.

It deliberately holds no production credentials. It can reach the research
PostgreSQL database, the research object-storage bucket and the control
plane API, and nothing else. Operations that need the backup repository --
building a fixture from a real package, reading a manifest -- are requested
over HTTP from the control plane, which already holds those credentials.
"""

__version__ = "0.4.0"
