from fastapi import APIRouter

from app.api.applications import router as applications_router
from app.api.backups import application_router as backup_application_router
from app.api.backups import backup_router, job_router
from app.api.ml import backup_ml_router
from app.api.ml import router as ml_router
from app.api.research import router as research_router
from app.api.scheduling import policy_router as verification_policy_router
from app.api.scheduling import router as scheduling_router
from app.api.system import router as system_router
from app.api.verifications import backup_verification_router, verification_router

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(system_router)
api_router.include_router(applications_router)
# Backup routes hung off an application share the /applications prefix; their
# paths are distinct from the Phase 1 application routes.
api_router.include_router(backup_application_router)
api_router.include_router(backup_router)
# Verification routes hung off a backup share the /backups prefix. They are
# registered after the backup inventory so the literal paths below
# (/statistics, /environment) are never shadowed by a {backup_id} match.
api_router.include_router(backup_verification_router)
api_router.include_router(verification_router)
api_router.include_router(job_router)
# Research routes are always mounted; every one of them refuses unless
# research mode is explicitly enabled, so mounting is not enabling.
api_router.include_router(research_router)
# Risk-prediction routes. The /backups routes are registered last so the
# literal backup paths above are never shadowed by a {backup_id} match.
api_router.include_router(ml_router)
api_router.include_router(backup_ml_router)
# Verification scheduling. Separate prefixes from the backup policy routes:
# a verification policy is not a backup policy.
api_router.include_router(verification_policy_router)
api_router.include_router(scheduling_router)

__all__ = ["api_router"]
