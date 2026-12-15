"""RecoverabilityLab verification worker.

This service restores a backup package into an isolated recovery environment
and validates it. It is deliberately a separate process with a separate
credential set from the control plane:

* It has **no** production database credentials.
* It has **read-only** access to the backup repository, so it cannot modify
  or delete a completed backup package.
* It has **no** credentials for production object storage.
* It can write only to the recovery PostgreSQL server and the recovery
  object-storage bucket, both of which exist solely for verification.

It does not manage containers and never receives the Docker socket.
"""
