"""Fixtures of the test suite.

A fixture states its data literally: a table of an earlier schema is the
CREATE TABLE statement of the commit that introduced it, not one built by the
collector. A test of an order uses rows in which every other order, such as
job ID or start time, differs from the one tested.
"""

import base64
import itertools
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import mysql.connector
import pytest
from testcontainers.community.mysql import MySqlContainer

from database_handler import TABLE_NAME, VERSION_TABLE_NAME, DatabaseHandler

REPOSITORY = Path(__file__).resolve().parent.parent
ROOT_PASSWORD = "root"
SCRAPYD_USERNAME = "scrapyd"
SCRAPYD_PASSWORD = "secret"

# The servers the suite runs on, each in one container for the session.
SERVERS = {"mariadb": "mariadb:11.8", "mysql": "mysql:8.4"}

# The type of a BIGINT UNSIGNED column as INFORMATION_SCHEMA shows it: MariaDB
# shows the display width of integer types, MySQL 8 does not.
BIGINT_UNSIGNED = {"mariadb": "bigint(20) unsigned", "mysql": "bigint unsigned"}

# CREATE_TABLE[n] is the statement that created job_stats at schema version
# n, as the collector of that version ran it, copied from its commit rather
# than built from database_handler.SCHEMAS, so that the tests do not compare
# the schemas of the code under test with themselves.
CREATE_TABLE = [
    # 765ac74, before #5.
    "CREATE TABLE job_stats ("
    "    job_id CHAR(32),"
    "    spider VARCHAR(255),"
    "    start_time DATETIME,"
    "    end_time DATETIME,"
    "    number_scraped SMALLINT,"
    "    dropped SMALLINT,"
    "    warnings SMALLINT,"
    "    errors SMALLINT,"
    "    max_mem BIGINT,"
    "    finish_reason VARCHAR(255)"
    ")",
    # The first parent of 56b76db, before #22.
    "CREATE TABLE job_stats ("
    "    job_id CHAR(32),"
    "    spider VARCHAR(255),"
    "    start_time DATETIME,"
    "    end_time DATETIME,"
    "    number_scraped INT UNSIGNED,"
    "    dropped INT UNSIGNED,"
    "    warnings INT UNSIGNED,"
    "    errors INT UNSIGNED,"
    "    max_mem BIGINT,"
    "    finish_reason VARCHAR(255)"
    ")",
    # 56b76db, before #24.
    "CREATE TABLE job_stats ("
    "    job_id CHAR(32),"
    "    spider VARCHAR(255),"
    "    start_time DATETIME,"
    "    end_time DATETIME,"
    "    number_scraped INT UNSIGNED,"
    "    dropped INT UNSIGNED,"
    "    warnings INT UNSIGNED,"
    "    errors INT UNSIGNED,"
    "    max_mem BIGINT,"
    "    finish_reason VARCHAR(255),"
    "    PRIMARY KEY (job_id),"
    "    INDEX spider_end_time (spider, end_time)"
    ")",
    # d3c145c, before #31, which recorded the schema version.
    "CREATE TABLE job_stats ("
    "    job_id CHAR(32),"
    "    project VARCHAR(255),"
    "    spider VARCHAR(255),"
    "    start_time DATETIME,"
    "    end_time DATETIME,"
    "    number_scraped INT UNSIGNED,"
    "    dropped INT UNSIGNED,"
    "    warnings INT UNSIGNED,"
    "    errors INT UNSIGNED,"
    "    max_mem BIGINT,"
    "    finish_reason VARCHAR(255),"
    "    responses INT UNSIGNED,"
    "    retries INT UNSIGNED,"
    "    status_403 INT UNSIGNED,"
    "    status_429 INT UNSIGNED,"
    "    criticals INT UNSIGNED,"
    "    stats JSON,"
    "    PRIMARY KEY (job_id),"
    "    INDEX project_spider_end_time (project, spider, end_time)"
    ")",
]

database_numbers = itertools.count(1)


class Server:
    def __init__(self, name, host, port):
        self.name = name
        self.host = host
        self.port = port
        self.bigint_unsigned = BIGINT_UNSIGNED[name]

    def connect(self, database=None):
        cnx = mysql.connector.connect(
            host=self.host,
            port=self.port,
            user="root",
            password=ROOT_PASSWORD,
            database=database,
            autocommit=True,
        )
        if self.name == "mysql":
            # MySQL 8 caches CREATE_TIME and the other table statistics in
            # INFORMATION_SCHEMA.TABLES for a day by default; the tests compare
            # CREATE_TIME before and after a run.
            cnx.cursor().execute("SET SESSION information_schema_stats_expiry = 0")
        return cnx


@pytest.fixture(scope="session", params=SERVERS)
def server(request):
    with MySqlContainer(SERVERS[request.param], root_password=ROOT_PASSWORD) as db:
        yield Server(
            request.param, db.get_container_host_ip(), int(db.get_exposed_port(3306))
        )


class Database:
    # A database of its own for one test, used as root with autocommit.
    def __init__(self, server, name):
        self.server = server
        self.name = name
        self.users = []
        root = server.connect()
        root.cursor().execute(f"CREATE DATABASE {name}")
        root.close()
        self.cnx = server.connect(name)

    def drop(self):
        cursor = self.cnx.cursor()
        cursor.execute(f"DROP DATABASE {self.name}")
        for user in self.users:
            cursor.execute(f"DROP USER '{user}'@'%'")
        self.cnx.close()

    def execute(self, statement, params=()):
        self.cnx.cursor().execute(statement, params)

    def query(self, statement, params=()):
        cursor = self.cnx.cursor(dictionary=True)
        cursor.execute(statement, params)
        return cursor.fetchall()

    def insert(self, table, **values):
        self.execute(
            f"INSERT INTO {table} ({', '.join(values)})"
            f" VALUES ({', '.join(['%s'] * len(values))})",
            tuple(values.values()),
        )

    def create_job_stats(self, version, options=""):
        # job_stats at the schema of the given version, with the statement of
        # the collector of that version and the given table options.
        self.execute(f"{CREATE_TABLE[version]} {options}")

    def record_versions(self, versions):
        # schema_version with the given versions, with the statement of
        # fad508d (#31), which created it, rather than the collector's code.
        self.execute(
            f"CREATE TABLE IF NOT EXISTS {VERSION_TABLE_NAME} ("
            "    version INT UNSIGNED NOT NULL,"
            "    recorded_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,"
            "    PRIMARY KEY (version)"
            ")"
        )
        for version in versions:
            self.insert(VERSION_TABLE_NAME, version=version)

    def handler(self, **environment):
        # A connected DatabaseHandler, which reads its configuration from the
        # environment.
        with mock.patch.dict(os.environ, self.environment(**environment)):
            handler = DatabaseHandler()
        handler.connect()
        return handler

    def environment(self, user="root", password=ROOT_PASSWORD):
        return {
            "DB_HOST": self.server.host,
            "DB_PORT": str(self.server.port),
            "DB_NAME": self.name,
            "DB_USER": user,
            "DB_PASSWORD": password,
        }

    def create_user(self, privileges):
        # A user with only the given privileges on this database.
        user = f"{self.name}_user"
        self.execute(f"CREATE USER '{user}'@'%' IDENTIFIED BY 'password'")
        self.execute(f"GRANT {privileges} ON {self.name}.* TO '{user}'@'%'")
        self.users.append(user)
        return {"user": user, "password": "password"}

    def tables(self):
        return [next(iter(row.values())) for row in self.query("SHOW TABLES")]

    def show_create_table(self, table):
        return self.query(f"SHOW CREATE TABLE {table}")[0]["Create Table"]

    def create_time(self, table):
        return self.query(
            "SELECT CREATE_TIME FROM information_schema.TABLES"
            " WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s",
            (self.name, table),
        )[0]["CREATE_TIME"]

    def snapshot(self):
        # The definition, creation time and rows of every table, to check
        # that a run changed nothing.
        return {
            table: (
                self.show_create_table(table),
                self.create_time(table),
                sorted(self.query(f"SELECT * FROM {table}"), key=repr),
            )
            for table in self.tables()
        }

    def recorded_versions(self):
        if VERSION_TABLE_NAME not in self.tables():
            return None
        rows = self.query(f"SELECT version FROM {VERSION_TABLE_NAME} ORDER BY 1")
        return [row["version"] for row in rows]

    def job_rows(self):
        # The rows of job_stats by job ID. stats is the value as the server
        # returns it: None for SQL NULL, the text "null" for the JSON value
        # null. parsed_stats is stats parsed from JSON, when it is not NULL.
        rows = {}
        for row in self.query(f"SELECT * FROM {TABLE_NAME}"):
            stats = row.get("stats")
            row["parsed_stats"] = None if stats is None else json.loads(stats)
            rows[row["job_id"]] = row
        return rows


@pytest.fixture
def database(server):
    database = Database(server, f"test_{next(database_numbers)}")
    yield database
    database.drop()


@pytest.fixture(scope="session")
def new_table_definition(server):
    # SHOW CREATE TABLE of job_stats as d3c145c, the last collector before
    # schema versions were recorded, created it: the collector creates and
    # upgrades the table to the same definition.
    database = Database(server, f"test_{next(database_numbers)}")
    database.create_job_stats(len(CREATE_TABLE) - 1)
    definition = database.show_create_table(TABLE_NAME)
    database.drop()
    return definition


class ScrapydStub:
    # Serves listjobs.json and the job logs as scrapyd does, behind Basic
    # auth, and records the paths requested.
    def __init__(self):
        self.finished = []
        self.logs = {}
        self.requests = []
        stub = self
        authorization = "Basic " + base64.b64encode(
            f"{SCRAPYD_USERNAME}:{SCRAPYD_PASSWORD}".encode()
        ).decode("ascii")

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                stub.requests.append(self.path)
                if self.headers.get("Authorization") != authorization:
                    self.respond(401, "text/plain", b"Unauthorized")
                elif self.path == "/listjobs.json":
                    body = {
                        "node_name": "stub",
                        "status": "ok",
                        "pending": [],
                        "running": [],
                        # Newest first, as scrapyd lists them
                        # (MemoryJobStorage.__iter__ in jobstorage.py).
                        "finished": sorted(
                            stub.finished,
                            key=lambda job: job["end_time"],
                            reverse=True,
                        ),
                    }
                    self.respond(200, "application/json", json.dumps(body).encode())
                elif self.path in stub.logs:
                    self.respond(200, "text/plain", stub.logs[self.path].encode())
                else:
                    self.respond(404, "text/plain", b"Not found")

            def respond(self, status, content_type, body):
                self.send_response(status)
                if status == 401:
                    self.send_header("WWW-Authenticate", 'Basic realm="Scrapyd"')
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()

    def add_job(
        self,
        job_id,
        spider,
        start_time,
        end_time,
        log="",
        project="realestate",
        log_url="file",
    ):
        # A finished job. log_url "file" serves the log at the path scrapyd
        # gives it. None gives a null log_url, as scrapyd 1.4.0 and later
        # give it when the log is not available; "absent" leaves the key
        # out, as scrapyd before 1.4.0 does for every job.
        job = {
            "id": job_id,
            "project": project,
            "spider": spider,
            "start_time": start_time,
            "end_time": end_time,
            "items_url": None,
        }
        if log_url == "file":
            job["log_url"] = f"/logs/{project}/{spider}/{job_id}.log"
            self.logs[job["log_url"]] = log
        elif log_url != "absent":
            job["log_url"] = log_url
        self.finished.append(job)

    def stop(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()


@pytest.fixture
def scrapyd():
    stub = ScrapydStub()
    yield stub
    stub.stop()


@pytest.fixture
def run(database, scrapyd):
    # Runs a script of the repository in a subprocess against the test's
    # database and the scrapyd stub, as the given database user. The scripts
    # do their work at import. Variables set here take precedence over a .env
    # file, which load_dotenv() does not let override the environment. With
    # setup, Python code that runs first in the same process, the script runs
    # with runpy.
    def run(script, setup=None, **user):
        environment = dict(os.environ)
        environment.update(database.environment(**user))
        environment.update(
            {
                "SCRAPYD_URL": scrapyd.url,
                "SCRAPYD_USERNAME": SCRAPYD_USERNAME,
                "SCRAPYD_PASSWORD": SCRAPYD_PASSWORD,
            }
        )
        command = [sys.executable, script]
        if setup is not None:
            command = [
                sys.executable,
                "-c",
                f"{setup}\nimport runpy\nrunpy.run_path({script!r}, run_name='__main__')",
            ]
        return subprocess.run(
            command,
            cwd=REPOSITORY,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
        )

    return run
