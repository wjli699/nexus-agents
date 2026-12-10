"""Scheduler HTTP surface (ROADMAP H1).

- GET  /scheduler/jobs             — every job's schedule, next run, last result
- POST /scheduler/jobs/{name}/run  — run one job now (testing / catch-up);
                                     waits for it and returns its new state
"""

from fastapi import APIRouter, HTTPException

from .. import scheduler

router = APIRouter(prefix="/scheduler", tags=["scheduler"])


def _require() -> scheduler.Scheduler:
    s = scheduler.get_instance()
    if s is None:
        raise HTTPException(status_code=503, detail="scheduler is disabled")
    return s


@router.get("/jobs")
async def list_jobs() -> dict:
    return {"jobs": _require().status()}


@router.post("/jobs/{name}/run")
async def run_job(name: str) -> dict:
    s = _require()
    job = s.jobs.get(name)
    if job is None:
        raise HTTPException(status_code=404, detail=f"no job named {name!r}")
    if job.state.running:
        raise HTTPException(status_code=409, detail=f"{name!r} is already running")
    await s.run_job(job)
    return next(j for j in s.status() if j["name"] == name)
