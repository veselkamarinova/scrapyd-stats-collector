import statistics
import sys
import mysql.connector
from dotenv import load_dotenv
from database_handler import DatabaseHandler, SUMMARY_TABLE_NAME


def median(values):
    # The median of the values that are not None, or None when there are
    # none. Of an even number of values, the mean of the middle two, as
    # MariaDB's MEDIAN() gives it.
    values = [value for value in values if value is not None]
    return statistics.median(values) if values else None


def ratio(numerator, denominator):
    # None when either count is unknown, or when the denominator is 0.
    if numerator is None or not denominator:
        return None
    return numerator / denominator


def kept_ratio(run):
    # The share of the run's items that the item pipelines kept.
    if run["dropped"] is None or run["number_scraped"] is None:
        return None
    return ratio(run["number_scraped"], run["number_scraped"] + run["dropped"])


def run_seconds(run):
    if run["start_time"] is None or run["end_time"] is None:
        return None
    return (run["end_time"] - run["start_time"]).total_seconds()


def summarize(runs):
    # One row of spider_summary, in the order of SUMMARY_COLUMNS, from the
    # runs of a project and spider, the latest first. A run without a stats
    # dump has finish_reason NULL and its counters NULL, except
    # number_scraped when the log has a LogStats line; a run with a dump has
    # its counters, 0 when the dump lacks them. A run that
    # closespider_itemcount ended reached the item limit of the spider and
    # counts like any other finished run.
    return (
        runs[0]["project"],
        runs[0]["spider"],
        runs[0]["end_time"],
        len(runs),
        median(kept_ratio(run) for run in runs),
        median(ratio(run["number_scraped"], run["responses"]) for run in runs),
        sum(run["finish_reason"] == "closespider_errorcount" for run in runs),
        sum(run["finish_reason"] is None for run in runs),
        sum(
            run["finish_reason"] is not None and run["number_scraped"] == 0
            for run in runs
        ),
        median(run["max_mem"] for run in runs),
        median(run_seconds(run) for run in runs),
    )


load_dotenv()

db_handler = DatabaseHandler()
db_handler.connect()
try:
    # The runs of a project and spider start at run_number 1.
    groups = []
    for run in db_handler.fetch_last_runs():
        if run["run_number"] == 1:
            groups.append([])
        groups[-1].append(run)
    rows = [summarize(runs) for runs in groups]
    db_handler.refill_spider_summary(rows)
except mysql.connector.Error as err:
    print(f"Failed refilling table {SUMMARY_TABLE_NAME}: {err}", file=sys.stderr)
    db_handler.close()
    sys.exit(1)
print(f"Refilled table {SUMMARY_TABLE_NAME} with {len(rows)} spider(s).")
db_handler.close()
