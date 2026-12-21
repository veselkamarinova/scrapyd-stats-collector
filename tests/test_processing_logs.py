import datetime
import pprint

import pytest

from database_handler import SCHEMA_VERSION, TABLE_NAME
from job_stats import JobStats

UTC = datetime.timezone.utc

JOB_A = "a" * 31 + "1"
JOB_B = "b" * 31 + "2"

# The stats dumps of the two jobs of the base fixture.
STATS_A = {
    "downloader/response_status_count/200": 1250,
    "downloader/response_status_count/403": 30,
    "downloader/response_status_count/429": 10,
    "finish_reason": "finished",
    "finish_time": datetime.datetime(2026, 11, 22, 9, 10, 0, 123456, tzinfo=UTC),
    "item_dropped_count": 15,
    "item_scraped_count": 1200,
    "log_count/CRITICAL": 1,
    "log_count/ERROR": 3,
    "log_count/WARNING": 20,
    "memusage/max": 123456789,
    "response_received_count": 1290,
    "retry/count": 10,
    "start_time": datetime.datetime(2026, 11, 22, 9, 0, 1, 654321, tzinfo=UTC),
}
STATS_B = {
    "downloader/response_status_count/200": 40,
    "finish_reason": "finished",
    "finish_time": datetime.datetime(2026, 11, 22, 9, 29, 59, 5),
    "item_scraped_count": 40,
    "memusage/max": 98765432,
    "response_received_count": 40,
    "start_time": datetime.datetime(2026, 11, 22, 9, 20, 0),
}

# The columns of the two jobs of the base fixture. DATETIME holds no
# fractional seconds: MariaDB truncates them, MySQL rounds them.
ROW_A = {
    "project": "realestate",
    "spider": "spider_a",
    "start_time": datetime.datetime(2026, 11, 22, 9, 0, 1),
    "end_time": datetime.datetime(2026, 11, 22, 9, 10),
    "number_scraped": 1200,
    "dropped": 15,
    "warnings": 20,
    "errors": 3,
    "max_mem": 123456789,
    "finish_reason": "finished",
    "responses": 1290,
    "retries": 10,
    "status_403": 30,
    "status_429": 10,
    "criticals": 1,
}
ROW_B = {
    "project": "realestate",
    "spider": "spider_b",
    "start_time": datetime.datetime(2026, 11, 22, 9, 20),
    "end_time": datetime.datetime(2026, 11, 22, 9, 30),
    "number_scraped": 40,
    "dropped": 0,
    "warnings": 0,
    "errors": 0,
    "max_mem": 98765432,
    "finish_reason": "finished",
    "responses": 40,
    "retries": 0,
    "status_403": 0,
    "status_429": 0,
    "criticals": 0,
}

# The columns that are NULL for a job without a stats dump, besides
# number_scraped, which comes from the last LogStats line of a log.
NO_STATS = dict.fromkeys(
    [
        "dropped",
        "warnings",
        "errors",
        "max_mem",
        "finish_reason",
        "responses",
        "retries",
        "status_403",
        "status_429",
        "criticals",
        "stats",
    ]
)

# The columns of job_stats before schema version 3 that every version has.
OLD_COLUMNS = (
    "job_id",
    "spider",
    "start_time",
    "end_time",
    "number_scraped",
    "dropped",
    "warnings",
    "errors",
    "max_mem",
    "finish_reason",
)


def make_log(stats=None, logstats=()):
    # A scrapy log with the given LogStats lines, as (pages, items), and the
    # stats dump, a dict that is written as pprint writes it or the text of
    # the dump.
    lines = ["2026-11-22 09:00:01 [scrapy.utils.log] INFO: Scrapy 2.13.3 started"]
    for pages, items in logstats:
        lines.append(
            "2026-11-22 09:01:01 [scrapy.extensions.logstats] INFO: Crawled "
            f"{pages} pages (at 60 pages/min), scraped {items} items (at 60 items/min)"
        )
    if stats is not None:
        if isinstance(stats, dict):
            stats = pprint.pformat(stats)
        lines.append(
            "2026-11-22 09:10:00 [scrapy.statscollectors] INFO: Dumping Scrapy stats:"
        )
        lines.append(stats)
        lines.append("2026-11-22 09:10:00 [scrapy.core.engine] INFO: Spider closed")
    return "\n".join(lines) + "\n"


def add_job_a(scrapyd, log=None, **job):
    scrapyd.add_job(
        JOB_A,
        "spider_a",
        "2026-11-22 09:00:01",
        "2026-11-22 09:10:00.000001",
        make_log(STATS_A) if log is None else log,
        **job,
    )


def add_job_b(scrapyd, log=None, **job):
    scrapyd.add_job(
        JOB_B,
        "spider_b",
        "2026-11-22 09:20:00",
        "2026-11-22 09:30:00.000001",
        make_log(STATS_B) if log is None else log,
        **job,
    )


def old_row(job_id, count=1):
    # A row of job_stats as an earlier collector stored it.
    return {
        "job_id": job_id,
        "spider": "spider_a",
        "start_time": datetime.datetime(2026, 11, 1, 9),
        "end_time": datetime.datetime(2026, 11, 1, 10),
        "number_scraped": count,
        "dropped": count,
        "warnings": count,
        "errors": count,
        "max_mem": None if count is None else 1000,
        "finish_reason": None if count is None else "finished",
    }


def add_stored_job(scrapyd, row):
    # Lists the job of a stored row as the oldest job, so that the run does
    # not report jobs that may have been lost.
    scrapyd.add_job(
        row["job_id"], row["spider"], str(row["start_time"]), str(row["end_time"])
    )


def columns(row, names):
    return {name: row[name] for name in names}


def assert_failures(result, count):
    assert result.returncode == 1
    assert result.stderr.endswith(f"{count} failure(s) during collection.\n")


def test_new_table(database, scrapyd, run, new_table_definition):
    # A run against an empty database creates job_stats at the latest schema
    # and stores both jobs; a second run fetches no log and stores nothing.
    add_job_a(scrapyd)
    add_job_b(scrapyd)
    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert database.show_create_table(TABLE_NAME) == new_table_definition
    assert "PRIMARY KEY (`job_id`)" in new_table_definition
    assert (
        "KEY `project_spider_end_time` (`project`,`spider`,`end_time`)"
        in new_table_definition
    )
    assert database.recorded_versions() == [SCHEMA_VERSION]
    rows = database.job_rows()
    assert sorted(rows) == [JOB_A, JOB_B]
    assert columns(rows[JOB_A], ROW_A) == ROW_A
    assert columns(rows[JOB_B], ROW_B) == ROW_B
    # The full dump, with datetime values as ISO 8601, timezone-aware ones
    # with their offset.
    assert rows[JOB_A]["parsed_stats"]["downloader/response_status_count/200"] == 1250
    assert (
        rows[JOB_A]["parsed_stats"]["start_time"] == "2026-11-22T09:00:01.654321+00:00"
    )
    assert rows[JOB_B]["parsed_stats"]["downloader/response_status_count/200"] == 40
    assert rows[JOB_B]["parsed_stats"]["finish_time"] == "2026-11-22T09:29:59.000005"
    valid = database.query(f"SELECT JSON_VALID(stats) AS valid FROM {TABLE_NAME}")
    assert [row["valid"] for row in valid] == [1, 1]

    scrapyd.requests.clear()
    snapshot = database.snapshot()
    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert database.snapshot() == snapshot
    assert scrapyd.requests == ["/listjobs.json"]


@pytest.mark.parametrize(
    "log, number_scraped",
    [
        pytest.param(
            make_log(logstats=[(100, 70), (200, 140), (300, 210)]),
            210,
            id="LogStats lines, no dump",
        ),
        pytest.param(make_log(), None, id="no LogStats line, no dump"),
        pytest.param(
            make_log("{'item_scraped_count': 210,\n 'finish_reason':", [(300, 210)]),
            210,
            id="dump that does not parse",
        ),
        pytest.param(
            make_log("{'a': " + "[" * 1000 + "]" * 1000 + "}", [(300, 210)]),
            210,
            id="dump nested too deep",
        ),
        pytest.param(
            make_log("{'item_scraped_count', 210}", [(300, 210)]),
            210,
            id="dump that is not a dict",
        ),
    ],
)
def test_job_without_stats_dump(database, scrapyd, run, log, number_scraped):
    # A job whose log has no stats dump that parses is stored with the
    # listjobs.json fields, the item count of the last LogStats line and the
    # stats unknown.
    add_job_a(scrapyd, log)
    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    row = database.job_rows()[JOB_A]
    expected = {
        **columns(ROW_A, ["project", "spider", "start_time", "end_time"]),
        "number_scraped": number_scraped,
        **NO_STATS,
    }
    assert columns(row, expected) == expected


def test_dump_with_expression(database, scrapyd, run, tmp_path):
    # A value in the dump that is not a literal is left out, never run.
    marker = tmp_path / "marker"
    dump = pprint.pformat(STATS_B)[:-1]
    dump += f",\n 'custom/call': __import__('os').system('touch {marker}')}}"
    add_job_b(scrapyd, make_log(dump))
    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert not marker.exists()
    row = database.job_rows()[JOB_B]
    assert columns(row, ROW_B) == ROW_B
    assert "custom/call" not in row["parsed_stats"]
    assert row["parsed_stats"]["item_scraped_count"] == 40


def test_stats_not_serializable(database, scrapyd, run):
    # A job whose stats JSON cannot hold is stored without them, and counted
    # as a failure; the other jobs are stored as before.
    add_job_a(scrapyd, make_log({**STATS_A, "custom/set": {1, 2}}))
    add_job_b(scrapyd)
    result = run("processing_logs.py")
    assert_failures(result, 1)
    assert f"Failed serializing stats for job ID {JOB_A}: " in result.stderr
    rows = database.job_rows()
    assert columns(rows[JOB_A], ROW_A) == ROW_A
    assert rows[JOB_A]["stats"] is None
    assert columns(rows[JOB_B], ROW_B) == ROW_B
    assert rows[JOB_B]["parsed_stats"]["item_scraped_count"] == 40


@pytest.mark.parametrize("log_url", [None, "absent"])
def test_log_not_available(database, scrapyd, run, log_url):
    # A job whose log_url is null or absent is stored from the listjobs.json
    # fields and counted as a failure once.
    add_job_a(scrapyd)
    add_job_b(scrapyd, log_url=log_url)
    result = run("processing_logs.py")
    assert_failures(result, 1)
    assert (
        f"Log of job ID {JOB_B} was not available: storing the job without stats."
        in result.stderr
    )
    rows = database.job_rows()
    assert columns(rows[JOB_A], ROW_A) == ROW_A
    expected = {
        **columns(ROW_B, ["project", "spider", "start_time", "end_time"]),
        "number_scraped": None,
        **NO_STATS,
    }
    assert columns(rows[JOB_B], expected) == expected

    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


def test_lost_jobs(database, scrapyd, run):
    # When the table has rows and the oldest listed job is not stored, jobs
    # that finished before it may have dropped out of the list.
    add_job_a(scrapyd)
    add_job_b(scrapyd)
    assert run("processing_logs.py").returncode == 0
    scrapyd.finished.clear()
    job_c, job_d = "c" * 30 + "03", "c" * 30 + "04"
    scrapyd.add_job(
        job_c, "spider_a", "2026-11-22 11:00:00", "2026-11-22 11:10:00.000001"
    )
    scrapyd.add_job(
        job_d, "spider_b", "2026-11-22 11:15:00", "2026-11-22 11:20:00.000001"
    )
    result = run("processing_logs.py")
    assert_failures(result, 1)
    assert (
        f"Oldest finished job ID {job_c} (end time 2026-11-22 11:10:00.000001) is "
        "not stored: jobs that finished before it may have been lost." in result.stderr
    )
    assert sorted(database.job_rows()) == [JOB_A, JOB_B, job_c, job_d]


def test_oldest_job_stored(database, scrapyd, run):
    # New jobs after a stored oldest job are no reason for a report, also
    # with an end time without microseconds.
    add_job_a(scrapyd)
    add_job_b(scrapyd)
    assert run("processing_logs.py").returncode == 0
    scrapyd.finished.clear()
    job_c, job_d = "c" * 30 + "03", "c" * 30 + "04"
    add_job_a(scrapyd)
    scrapyd.add_job(job_c, "spider_b", "2026-11-22 09:50:00", "2026-11-22 10:00:00")
    scrapyd.add_job(
        job_d, "spider_b", "2026-11-22 10:20:00", "2026-11-22 10:30:00.000001"
    )
    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert sorted(database.job_rows()) == [JOB_A, JOB_B, job_c, job_d]


@pytest.mark.parametrize("with_rows", [False, True], ids=["empty table", "rows"])
def test_empty_finished_list(database, scrapyd, run, with_rows):
    if with_rows:
        add_job_a(scrapyd)
        assert run("processing_logs.py").returncode == 0
        scrapyd.finished.clear()
    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


def test_rows_check_fails(database, scrapyd, run):
    # A database error in the check for rows is a failure; the jobs are
    # still stored. The check queries a missing table to make it fail.
    add_job_a(scrapyd)
    assert run("processing_logs.py").returncode == 0
    scrapyd.finished.clear()
    add_job_b(scrapyd)
    job_c = "c" * 30 + "03"
    scrapyd.add_job(job_c, "spider_b", "2026-11-22 09:50:00", "2026-11-22 10:00:00")
    setup = (
        "from unittest import mock\n"
        "import database_handler\n"
        "has_rows = database_handler.DatabaseHandler.has_rows\n"
        "def failing_has_rows(self):\n"
        "    with mock.patch.object(database_handler, 'TABLE_NAME', 'missing'):\n"
        "        return has_rows(self)\n"
        "database_handler.DatabaseHandler.has_rows = failing_has_rows\n"
    )
    result = run("processing_logs.py", setup=setup)
    assert_failures(result, 1)
    assert "Failed checking whether missing has rows: " in result.stderr
    assert sorted(database.job_rows()) == [JOB_A, JOB_B, job_c]


def test_lost_jobs_and_log_not_available(database, scrapyd, run):
    # The oldest listed job is not stored and has no log: both are reported,
    # the job is stored, and the next run reports neither.
    add_job_b(scrapyd)
    assert run("processing_logs.py").returncode == 0
    scrapyd.finished.clear()
    add_job_a(scrapyd, log_url=None)
    add_job_b(scrapyd)
    result = run("processing_logs.py")
    assert_failures(result, 2)
    assert (
        f"Oldest finished job ID {JOB_A} (end time 2026-11-22 09:10:00.000001) is "
        "not stored: jobs that finished before it may have been lost." in result.stderr
    )
    assert f"Log of job ID {JOB_A} was not available" in result.stderr
    row = database.job_rows()[JOB_A]
    assert columns(row, NO_STATS) == NO_STATS
    assert row["number_scraped"] is None

    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


def test_job_already_stored(database, capsys):
    # An insert of a job that an overlapping run stored already is not a
    # failure.
    handler = database.handler()
    assert handler.prepare_table()
    job = JobStats.create_without_stats(
        JOB_A, "realestate", "spider_a", "2026-11-22 09:00:01", "2026-11-22 09:10", 5
    )
    assert handler.insert_job_stats(job)
    assert handler.insert_job_stats(job)
    handler.close()
    assert f"Job ID {JOB_A} is already stored." in capsys.readouterr().out
    assert sorted(database.job_rows()) == [JOB_A]


@pytest.mark.parametrize(
    "version, recorded",
    [
        pytest.param(0, None, id="version 0"),
        pytest.param(1, None, id="version 1"),
        pytest.param(2, None, id="version 2"),
        pytest.param(3, None, id="version 3 without schema_version"),
        pytest.param(3, [], id="version 3, empty schema_version"),
        pytest.param(3, [0, 1, 2], id="version 3, stopped before its record"),
        pytest.param(3, [3], id="version 3 recorded"),
        pytest.param(2, [2], id="version 2 recorded"),
        pytest.param(None, [0, 1, 2], id="no table, versions 0 to 2 recorded"),
    ],
)
def test_upgrade(database, scrapyd, run, new_table_definition, version, recorded):
    # job_stats as an earlier collector left it is brought to the latest
    # schema in one run, keeps its rows and gets the jobs stored; the next run
    # changes nothing.
    old_rows = [old_row("d" * 31 + "1", 32767), old_row("d" * 31 + "2", None)]
    if version is not None:
        database.create_job_stats(version)
        for row in old_rows:
            database.insert(TABLE_NAME, **row)
        create_time = database.create_time(TABLE_NAME)
    if recorded is not None:
        database.record_versions(recorded)
    add_stored_job(scrapyd, old_rows[0])
    add_job_a(scrapyd)
    add_job_b(scrapyd)
    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    first = SCHEMA_VERSION if version is None else version
    for step in range(first + 1, SCHEMA_VERSION + 1):
        assert f"Upgraded table job_stats to schema version {step}." in result.stdout
    if first == SCHEMA_VERSION:
        assert "Upgraded" not in result.stdout
    if version == SCHEMA_VERSION:
        assert database.create_time(TABLE_NAME) == create_time
    assert database.show_create_table(TABLE_NAME) == new_table_definition
    expected_versions = set(recorded or []) | set(range(first, SCHEMA_VERSION + 1))
    assert database.recorded_versions() == sorted(expected_versions)
    rows = database.job_rows()
    assert columns(rows[JOB_A], ROW_A) == ROW_A
    assert columns(rows[JOB_B], ROW_B) == ROW_B
    if version is not None:
        new_columns = ["project", "responses", "retries", "status_403"]
        new_columns += ["status_429", "criticals", "stats"]
        for row in old_rows:
            stored = rows[row["job_id"]]
            assert columns(stored, OLD_COLUMNS) == row
            assert columns(stored, new_columns) == dict.fromkeys(new_columns)

    snapshot = database.snapshot()
    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert "schema version" not in result.stdout
    assert database.snapshot() == snapshot


DUPLICATE_1 = "e" * 31 + "1"
DUPLICATE_2 = "e" * 31 + "2"
NEGATIVE = "e" * 31 + "3"
NO_MATCH = "match no schema version. The closest is version {}, which differs in: "
NEWER = (
    "schema version 4 is recorded, which is newer than the latest schema version "
    "of this collector, 3."
)


@pytest.mark.parametrize(
    "version, changes, recorded, rows, messages",
    [
        pytest.param(
            1,
            [],
            None,
            [old_row(DUPLICATE_1), old_row(DUPLICATE_1)]
            + [old_row(DUPLICATE_2), old_row(DUPLICATE_2)],
            [
                "job ID(s) stored more than once, which the primary key does not "
                "allow: ",
                DUPLICATE_1,
                DUPLICATE_2,
            ],
            id="duplicate job IDs",
        ),
        pytest.param(
            0,
            [],
            None,
            [old_row(DUPLICATE_1), old_row(DUPLICATE_1), old_row(NEGATIVE, -1)]
            + [old_row(None)],
            [
                "negative counts, which an unsigned column cannot hold, in job "
                f"ID(s) {NEGATIVE}.",
                "job ID(s) stored more than once, which the primary key does not "
                f"allow: {DUPLICATE_1}.",
                "1 row(s) without a job ID, which the primary key does not allow.",
            ],
            id="duplicate job ID, negative counts, no job ID",
        ),
        pytest.param(
            2,
            ["ADD COLUMN project VARCHAR(255) AFTER job_id"],
            None,
            [old_row(DUPLICATE_1)],
            [NO_MATCH.format(2) + "extra column project varchar(255)."],
            id="project column added",
        ),
        pytest.param(
            0,
            ["ADD INDEX spider_end_time (spider, end_time)"],
            None,
            [old_row(DUPLICATE_1)],
            [
                NO_MATCH.format(0)
                + "extra index INDEX spider_end_time (spider, end_time)."
            ],
            id="index added",
        ),
        pytest.param(
            0,
            ["ADD PRIMARY KEY (job_id)"],
            None,
            [old_row(DUPLICATE_1)],
            [NO_MATCH.format(0) + "extra index PRIMARY KEY (job_id)."],
            id="version 0, primary key added",
        ),
        pytest.param(
            1,
            ["ADD PRIMARY KEY (job_id)"],
            None,
            [old_row(DUPLICATE_1)],
            [NO_MATCH.format(1) + "extra index PRIMARY KEY (job_id)."],
            id="version 1, primary key added",
        ),
        pytest.param(
            1,
            ["ADD PRIMARY KEY (job_id), ADD INDEX spider_end (spider, end_time)"],
            None,
            [old_row(DUPLICATE_1)],
            [
                NO_MATCH.format(1)
                + "extra index PRIMARY KEY (job_id); "
                + "extra index INDEX spider_end (spider, end_time)."
            ],
            id="version 1, primary key and other index added",
        ),
        pytest.param(
            1,
            [
                "ADD PRIMARY KEY (job_id), "
                "ADD INDEX spider_end_time (end_time, spider)"
            ],
            None,
            [old_row(DUPLICATE_1)],
            [
                NO_MATCH.format(2)
                + "index spider_end_time is on (end_time, spider), expected "
                + "(spider, end_time)."
            ],
            id="version 1, index on other columns added",
        ),
        pytest.param(
            3,
            [
                ", ".join(
                    f"MODIFY {name} BIGINT UNSIGNED"
                    for name in ("number_scraped", "dropped", "warnings", "errors")
                )
            ],
            None,
            [old_row(DUPLICATE_1, 5000000000)],
            [
                NO_MATCH.format(3),
                "column number_scraped is {bigint}, expected INT UNSIGNED",
                "column errors is {bigint}, expected INT UNSIGNED",
            ],
            id="version 3, counts widened",
        ),
        pytest.param(
            1,
            ["MODIFY dropped BIGINT UNSIGNED"],
            None,
            [old_row(DUPLICATE_1)],
            [NO_MATCH.format(1) + "column dropped is {bigint}, expected INT UNSIGNED."],
            id="version 1, count widened",
        ),
        pytest.param(
            3,
            ["DROP COLUMN responses"],
            [3],
            [old_row(DUPLICATE_1)],
            [NO_MATCH.format(3) + "missing column responses INT UNSIGNED."],
            id="version 3 recorded, column dropped",
        ),
        pytest.param(
            2,
            [],
            [3],
            [old_row(DUPLICATE_1)],
            [
                "schema version 3 is recorded, but its columns and indexes are "
                "those of version 2."
            ],
            id="version 3 recorded, table at version 2",
        ),
        pytest.param(3, [], [4], [old_row(DUPLICATE_1)], [NEWER], id="version 4"),
        pytest.param(
            2,
            [],
            [2, 3, 4],
            [old_row(DUPLICATE_1)],
            [NEWER],
            id="versions 2 to 4, table at version 2",
        ),
        pytest.param(None, [], [4], [], [NEWER], id="version 4, no table"),
    ],
)
def test_upgrade_stops(
    database, scrapyd, run, server, version, changes, recorded, rows, messages
):
    # A table that a step cannot upgrade, that was changed by hand or that is
    # behind or ahead of its recorded version stops the run before anything
    # is created, recorded or altered.
    if version is not None:
        database.create_job_stats(version)
        for change in changes:
            database.execute(f"ALTER TABLE {TABLE_NAME} {change}")
        for row in rows:
            database.insert(TABLE_NAME, **row)
    if recorded is not None:
        database.record_versions(recorded)
    add_job_a(scrapyd)
    snapshot = database.snapshot()
    result = run("processing_logs.py")
    assert result.returncode == 1
    for message in messages:
        assert message.format(bigint=server.bigint_unsigned) in result.stderr
    assert "Failed upgrading table job_stats: " in result.stderr
    assert "Traceback" not in result.stderr
    assert database.snapshot() == snapshot
    assert scrapyd.requests == []


@pytest.mark.parametrize("options", ["ENGINE=MyISAM", "ROW_FORMAT=COMPACT"])
def test_failed_step(database, scrapyd, run, options):
    # A step that fails stops the run after the steps before it were applied
    # and recorded; once the table is fixed, the next run continues.
    old = old_row("d" * 31 + "1")
    database.create_job_stats(0, options)
    database.insert(TABLE_NAME, **old)
    add_stored_job(scrapyd, old)
    add_job_a(scrapyd)
    result = run("processing_logs.py")
    assert result.returncode == 1
    assert "Failed upgrading table job_stats to schema version 2: " in result.stderr
    assert database.recorded_versions() == [0, 1]
    assert sorted(database.job_rows()) == [old["job_id"]]

    database.execute(f"ALTER TABLE {TABLE_NAME} ENGINE=InnoDB ROW_FORMAT=DYNAMIC")
    result = run("processing_logs.py")
    assert result.returncode == 0, result.stderr
    assert database.recorded_versions() == [0, 1, 2, 3]
    assert sorted(database.job_rows()) == sorted([old["job_id"], JOB_A])


@pytest.mark.parametrize("version", [0, None], ids=["version 0", "no table"])
def test_privileges(database, scrapyd, run, version):
    # The privileges the README lists for the collector suffice to upgrade a
    # table and to create one.
    if version is not None:
        database.create_job_stats(version)
    user = database.create_user("SELECT, INSERT, CREATE, ALTER, INDEX")
    add_job_a(scrapyd)
    result = run("processing_logs.py", **user)
    assert result.returncode == 0, result.stderr
    first = SCHEMA_VERSION if version is None else version
    assert database.recorded_versions() == list(range(first, SCHEMA_VERSION + 1))
    assert sorted(database.job_rows()) == [JOB_A]
