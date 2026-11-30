"""Manage a dedicated, socket-only development server and its SetFlow databases."""

import argparse
import hashlib
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo


ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".local"
DATA = STATE / "postgres"
PORT = 55434
OWNER = "setflow_owner"
APP = "setflow_app"
SCHEMA_FILES = ("schema.sql", "triggers.sql", "views.sql")
APP_GRANTS = """
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO setflow_app;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO setflow_app;
GRANT EXECUTE ON FUNCTION create_draft(text, text),
    replace_draft_tracks(bigint, bigint[], bigint[]),
    finalize_set(bigint, timestamptz, smallint[]) TO setflow_app;
"""


def socket_path():
    local_socket = STATE / "socket"
    if len(os.fsencode(local_socket / f".s.PGSQL.{PORT}")) <= 95:
        return local_socket
    digest = hashlib.sha256(os.fsencode(ROOT)).hexdigest()[:14]
    return Path("/tmp") / f"setflow-{os.getuid()}-{digest}"


def database_name(profile):
    if not profile.isascii() or not profile.replace("_", "").isalnum() or len(profile) > 40:
        raise ValueError("Use a database profile with letters, numbers, or underscores.")
    return f"setflow_{profile.lower()}"


def dsn(profile, role=OWNER):
    return make_conninfo(host=str(socket_path()), port=PORT, dbname=database_name(profile), user=role)


def bindir():
    return Path(subprocess.check_output([os.environ.get("PG_CONFIG", "pg_config"), "--bindir"], text=True).strip())


def start():
    binaries = bindir()
    STATE.mkdir(mode=0o700, exist_ok=True)
    socket = socket_path()
    socket.mkdir(mode=0o700, exist_ok=True)
    if socket.is_symlink() or socket.stat().st_uid != os.getuid() or socket.stat().st_mode & 0o077:
        raise RuntimeError(f"SetFlow needs a private socket directory owned by this account at {socket}")
    if not (DATA / "PG_VERSION").is_file():
        subprocess.run(
            [binaries / "initdb", "-D", DATA, "-U", OWNER, "--auth-local=trust",
             "--auth-host=reject", "--locale=C", "--encoding=UTF8"],
            check=True,
        )
    status = subprocess.run([binaries / "pg_ctl", "-D", DATA, "status"], capture_output=True).returncode
    if status != 0:
        options = shlex.join(["-k", str(socket), "-c", "listen_addresses=", "-p", str(PORT)])
        subprocess.run([binaries / "pg_ctl", "-D", DATA, "-l", STATE / "postgres.log",
                        "-o", options, "-w", "start"], check=True)


def initialize(profile):
    start()
    name = database_name(profile)
    with psycopg.connect(dsn(profile), dbname="postgres", autocommit=True) as connection:
        if connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (APP,)).fetchone() is None:
            connection.execute("CREATE ROLE setflow_app LOGIN")
        if connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone() is None:
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with psycopg.connect(dsn(profile)) as connection:
        if connection.execute("SELECT to_regclass('public.track')").fetchone()[0] is None:
            for filename in SCHEMA_FILES:
                connection.execute((ROOT / "database" / filename).read_text(encoding="utf-8"))
        connection.execute(APP_GRANTS)
    print(f"Database ready: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("start")
    commands.add_parser("stop")
    commands.add_parser("init").add_argument("profile")
    run = commands.add_parser("run")
    run.add_argument("profile")
    run.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.action == "start":
        start()
    elif args.action == "stop":
        subprocess.run([bindir() / "pg_ctl", "-D", DATA, "-m", "fast", "-w", "stop"], check=True)
    elif args.action == "init":
        initialize(args.profile)
    else:
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("Supply a command after the profile.")
        start()
        program = sys.executable if command[0] == "python" else command[0]
        os.chdir(ROOT)
        os.execvpe(program, [program, *command[1:]], {
            **os.environ, "SETFLOW_DSN": dsn(args.profile, APP), "SETFLOW_OWNER_DSN": dsn(args.profile),
        })


if __name__ == "__main__":
    main()
