#!/usr/bin/env python3
"""
Standalone script to run ingestion and processing for a specific day on demand.

This script performs three main actions:
1. Collects all events for a specified day from the local ActivityWatch instance.
2. Sends these events to the unified LifeLog server (/api/v1/ingest).
3. Runs batch processing directly for that day, bypassing the scheduled time check.
"""

import asyncio
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# Add project root to sys.path to allow for sibling imports
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.append(PROJECT_ROOT)

from central_server.processing_service.batch_processor import run_batch_processing
from central_server.processing_service.logic.settings import settings as service_settings
from local_daemon.collector import ActivityWatchCollector
from local_daemon.sender import send_data_to_server

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
log = logging.getLogger(__name__)


def collect_events_for_day(collector: ActivityWatchCollector, target_date: date):
    """Collects all ActivityWatch events for the specified day."""
    local_tz = ZoneInfo(service_settings.LOCAL_TZ)

    start_of_day_local = datetime.combine(target_date, datetime.min.time(), tzinfo=local_tz)
    end_of_day_local = datetime.combine(target_date, datetime.max.time(), tzinfo=local_tz)

    start_utc = start_of_day_local.astimezone(ZoneInfo("UTC"))
    end_utc = end_of_day_local.astimezone(ZoneInfo("UTC"))

    log.info(f"Collecting events for {target_date} from {start_utc} to {end_utc}")
    events = collector.collect_all_events(start_utc, end_utc)
    log.info(f"Collected {len(events)} events from ActivityWatch.")
    return events


def main(target_date_str: str):
    """Main function to collect, ingest, and process a specific day."""
    log.info(f"--- Starting on-demand ingestion and processing for: {target_date_str} ---")
    try:
        target_date = datetime.strptime(target_date_str, "%Y-%m-%d").date()
    except ValueError:
        log.error("Invalid date format. Please use YYYY-MM-DD.")
        return

    log.info("--- Step 1: Collecting events from ActivityWatch ---")
    collector = ActivityWatchCollector()
    events = collect_events_for_day(collector, target_date)

    if not events:
        log.warning("No events collected. Skipping ingestion and processing.")
        return

    log.info(f"--- Step 2: Sending {len(events)} events to the unified ingestion endpoint ---")
    if not send_data_to_server(events):
        log.error("Failed to send data to server. Aborting processing.")
        return
    log.info("Data successfully ingested into PostgreSQL.")

    log.info(f"--- Step 3: Running batch processing for {target_date} ---")
    asyncio.run(run_batch_processing(target_date, process_at_utc=datetime.now(timezone.utc)))
    log.info(f"--- On-demand script for {target_date_str} finished ---")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        date_to_process = sys.argv[1]
    else:
        local_tz = ZoneInfo(service_settings.LOCAL_TZ)
        yesterday = datetime.now(local_tz).date() - timedelta(days=1)
        date_to_process = yesterday.strftime("%Y-%m-%d")
        log.info(
            f"No date provided. Defaulting to yesterday ({service_settings.LOCAL_TZ}): {date_to_process}"
        )

    main(date_to_process)
