"""Worker delle automazioni. Avvio: `python -m app.cli worker` (un solo processo per evitare job duplicati)."""
from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import get_settings
from app.db import init_db, session_scope
from app import jobs

log = logging.getLogger("alchimia.scheduler")


def _wrap(fn, name):
    def run():
        log.info("Avvio job %s", name)
        try:
            with session_scope() as db:
                res = fn(db)
            log.info("Job %s completato: %s", name, res)
        except Exception:  # noqa: BLE001
            log.exception("Job %s fallito", name)
    return run


def build_scheduler(background: bool = False):
    s = get_settings()
    cls = BackgroundScheduler if background else BlockingScheduler
    sch = cls(timezone=s.timezone, job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 3600})
    sch.add_job(_wrap(jobs.run_daily, "daily"), CronTrigger(hour=s.daily_hour, minute=s.daily_minute), id="daily")
    # alle 9:15 italiane la giornata Meta di ieri è chiusa: aggiornamento e riepilogo definitivi
    sch.add_job(_wrap(jobs.run_daily, "daily_refresh"), CronTrigger(hour=9, minute=15), id="daily_refresh")
    sch.add_job(_wrap(jobs.run_recent, "recent"), CronTrigger(hour="0,12,18", minute=5), id="recent")
    sch.add_job(_wrap(jobs.run_weekly, "weekly"), CronTrigger(day_of_week=s.weekly_day, hour=s.weekly_hour, minute=0), id="weekly")
    sch.add_job(_wrap(jobs.run_monthly, "monthly"), CronTrigger(day=s.monthly_day, hour=s.monthly_hour, minute=0), id="monthly")
    return sch


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    init_db()
    sch = build_scheduler()
    for j in sch.get_jobs():
        log.info("Pianificato %s: %s", j.id, j.trigger)
    sch.start()
