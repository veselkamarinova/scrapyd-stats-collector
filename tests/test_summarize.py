import datetime

import pytest

from database_handler import SCHEMA_VERSION, SUMMARY_TABLE_NAME, TABLE_NAME

START = datetime.datetime(2026, 12, 1)


@pytest.fixture(autouse=True)
def job_stats(database):
    database.create_job_stats(SCHEMA_VERSION)


def add_run(
    database,
    job_id,
    end_time,
    seconds=60,
    number_scraped=10,
    dropped=0,
    responses=10,
    max_mem=1000,
    finish_reason="finished",
    project="p",
    spider="s",
):
    database.insert(
        TABLE_NAME,
        job_id=job_id,
        project=project,
        spider=spider,
        start_time=end_time - datetime.timedelta(seconds=seconds),
        end_time=end_time,
        number_scraped=number_scraped,
        dropped=dropped,
        responses=responses,
        max_mem=max_mem,
        finish_reason=finish_reason,
    )


def summary(database):
    rows = database.query(f"SELECT * FROM {SUMMARY_TABLE_NAME}")
    return {(row["project"], row["spider"]): row for row in rows}


def test_last_runs(database, run):
    # One row per project and spider from its last 8 runs by end time; rows
    # without a project are left out. Job IDs and start times fall as end
    # times rise, so that only the order by end time picks these runs.
    for number in range(10):
        # The two oldest runs would move the median of max_mem.
        max_mem = 10**9 if number < 2 else number * 1000
        end_time = START + datetime.timedelta(days=number)
        add_run(
            database,
            f"p{9 - number:031d}",
            end_time,
            seconds=number * 2 * 86400,
            max_mem=max_mem,
        )
    for number in range(2):
        end_time = START + datetime.timedelta(days=number)
        add_run(database, f"q{number:031d}", end_time, project="q")
    add_run(database, "x" * 32, START + datetime.timedelta(days=20), project=None)
    result = run("summarize.py")
    assert result.returncode == 0, result.stderr
    assert "Refilled table spider_summary with 2 spider(s)." in result.stdout
    rows = summary(database)
    assert sorted(rows) == [("p", "s"), ("q", "s")]
    assert rows["p", "s"]["runs"] == 8
    assert rows["p", "s"]["last_end_time"] == START + datetime.timedelta(days=9)
    assert rows["p", "s"]["median_max_mem"] == 5500
    assert rows["q", "s"]["runs"] == 2
    assert rows["q", "s"]["last_end_time"] == START + datetime.timedelta(days=1)


def test_columns(database, run):
    # Each column, from 4 runs, so that a median of an even number of values
    # is the mean of the middle two.
    day = datetime.timedelta(days=1)
    # Kept ratio 0.9, 0.9 items per response; the item limit is no
    # closespider_errorcount.
    add_run(
        database,
        "1" * 32,
        START + 4 * day,
        60,
        90,
        10,
        100,
        400,
        "closespider_itemcount",
    )
    # Kept ratio 0.75, 0.5 items per response.
    add_run(
        database,
        "2" * 32,
        START + 3 * day,
        120,
        30,
        10,
        60,
        200,
        "closespider_errorcount",
    )
    # No ratio from 0 counts; a run with a dump that scraped 0 items.
    add_run(database, "3" * 32, START + 2 * day, 180, 0, 0, 0, 100)
    # A run without a stats dump, with the item count 0 of a LogStats line,
    # which zero_item_runs does not count.
    add_run(database, "4" * 32, START + day, 240, 0, None, None, None, None)
    # A run without a stats dump or a LogStats line.
    add_run(database, "5" * 32, START, 60, None, None, None, None, None, spider="t")
    result = run("summarize.py")
    assert result.returncode == 0, result.stderr
    rows = summary(database)
    assert rows["p", "s"] == {
        "project": "p",
        "spider": "s",
        "last_end_time": START + 4 * day,
        "runs": 4,
        "median_kept_ratio": pytest.approx(0.825),
        "median_items_per_response": pytest.approx(0.7),
        "closespider_errorcount_runs": 1,
        "no_stats_runs": 1,
        "zero_item_runs": 1,
        "median_max_mem": 200,
        "median_run_seconds": 150,
    }
    assert rows["p", "t"] == {
        "project": "p",
        "spider": "t",
        "last_end_time": START,
        "runs": 1,
        "median_kept_ratio": None,
        "median_items_per_response": None,
        "closespider_errorcount_runs": 0,
        "no_stats_runs": 1,
        "zero_item_runs": 0,
        "median_max_mem": None,
        "median_run_seconds": 60,
    }


def test_empty_source(database, run):
    result = run("summarize.py")
    assert result.returncode == 0, result.stderr
    assert "Refilled table spider_summary with 0 spider(s)." in result.stdout
    assert summary(database) == {}


def test_refill(database, run):
    # A refill replaces the rows without creating the table again.
    add_run(database, "1" * 32, START)
    assert run("summarize.py").returncode == 0
    definition = database.show_create_table(SUMMARY_TABLE_NAME)
    create_time = database.create_time(SUMMARY_TABLE_NAME)
    database.execute(f"DELETE FROM {TABLE_NAME}")
    add_run(database, "2" * 32, START, spider="t")
    result = run("summarize.py")
    assert result.returncode == 0, result.stderr
    assert sorted(summary(database)) == [("p", "t")]
    assert database.show_create_table(SUMMARY_TABLE_NAME) == definition
    assert database.create_time(SUMMARY_TABLE_NAME) == create_time


def test_failed_refill(database, run):
    # A refill whose INSERT fails rolls back its DELETE.
    add_run(database, "1" * 32, START)
    assert run("summarize.py").returncode == 0
    database.execute(f"ALTER TABLE {SUMMARY_TABLE_NAME} MODIFY spider VARCHAR(3)")
    add_run(database, "2" * 32, START, spider="long_spider")
    result = run("summarize.py")
    assert result.returncode == 1
    assert result.stderr.startswith("Failed refilling table spider_summary: 1406 ")
    assert sorted(summary(database)) == [("p", "s")]


def test_without_delete_privilege(database, run):
    # summarize.py needs DELETE, besides the privileges of the collector.
    add_run(database, "1" * 32, START)
    assert run("summarize.py").returncode == 0
    add_run(database, "2" * 32, START, spider="t")
    user = database.create_user("SELECT, INSERT, CREATE")
    result = run("summarize.py", **user)
    assert result.returncode == 1
    assert result.stderr.startswith("Failed refilling table spider_summary: 1142 ")
    assert "DELETE command denied" in result.stderr
    assert sorted(summary(database)) == [("p", "s")]
