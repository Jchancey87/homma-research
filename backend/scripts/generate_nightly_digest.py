#!/usr/bin/env python3
"""
backend/scripts/generate_nightly_digest.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
CLI tool to generate the Nightly Email Digest, review the top 10 extended hours gainers,
identify the top 5 continuation candidates, print key levels for level alerts, and
render continuation candlestick charts.

Usage:
  # Review today's top 10 & print top 5 watchlist with key levels and charts:
  python backend/scripts/generate_nightly_digest.py --dry-run

  # Run for a specific date and sync to watchlist:
  python backend/scripts/generate_nightly_digest.py --date 2026-08-26 --dry-run

  # Generate chart and key levels for a specific ticker:
  python backend/scripts/generate_nightly_digest.py --ticker CRE

  # Send the full email digest with inline embedded charts:
  python backend/scripts/generate_nightly_digest.py --email
"""

import os
import sys
import argparse
from datetime import datetime

# Allow imports from backend/ and repo root
_backend = os.path.normpath(os.path.join(os.path.dirname(__file__), '..'))
_repo = os.path.dirname(_backend)
if _repo not in sys.path:
    sys.path.insert(0, _repo)
if _backend not in sys.path:
    sys.path.insert(0, _backend)

from validation import EASTERN_TZ
from jobs.daily_analysis_report import run_report_for_date


def main():
    eastern = EASTERN_TZ
    default_date = datetime.now(eastern).strftime('%Y-%m-%d')

    parser = argparse.ArgumentParser(description='Nightly Market Digest & Continuation Watchlist Generator')
    parser.add_argument('--date', default=default_date, help='YYYY-MM-DD trading session date')
    parser.add_argument('--dry-run', action='store_true', help='Print report and charts locally without emailing')
    parser.add_argument('--email', action='store_true', help='Send the email digest to configured recipient')
    parser.add_argument('--ticker', default=None, help='Generate chart and key levels for a specific symbol on demand')
    parser.add_argument('--no-save-watchlist', action='store_true', help='Skip saving picks to database watchlist table')

    args = parser.parse_args()

    # If --email is set, dry_run is False; otherwise default to dry_run unless specified
    dry_run = not args.email if not args.dry_run else True

    run_report_for_date(
        target_date=args.date,
        dry_run=dry_run,
        save_watchlist=not args.no_save_watchlist,
        custom_ticker=args.ticker
    )


if __name__ == '__main__':
    main()
