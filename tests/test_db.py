"""PostgreSQL loader and schema: safe re-runs, --replace, --dry-run, migrations.

Uses the database in $ADSB_TEST_DSN, or postgresql://postgres@localhost/adsb_loader_test
(created if the server is there and the database is not). Skipped when no
server is reachable. Every test starts from an empty database: the adsb
schema is dropped first, so never point ADSB_TEST_DSN at a database you use.

    ADSB_TEST_DSN=postgresql://postgres@localhost:5432/adsb_loader_test python3 -m pytest -q -m db tests
"""

import os
import subprocess
import sys

import pyarrow.parquet as pq
import pytest

psycopg2 = pytest.importorskip("psycopg2")
from psycopg2.extensions import make_dsn, parse_dsn  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "converter", "build")
sys.path.insert(0, os.path.join(ROOT, "db"))
import load_parquet as L  # noqa: E402
import migrate  # noqa: E402

pytestmark = pytest.mark.db

DSN = os.environ.get("ADSB_TEST_DSN", "postgresql://postgres@localhost/adsb_loader_test")
TABLES = ["aircraft", "messages"] + L.CHILD_TABLES

# beast2parquet's tables for the scripted capture (tests/test_pipeline.py checks the Parquet side)
ENCOUNTER_ROWS = {
    "aircraft": 8, "messages": 25240, "identification": 840, "airborne_position": 8400,
    "surface_position": 600, "velocity": 8400, "altitude_reply": 1400, "identity_reply": 1400,
    "all_call": 4200, "emergency_status": 0, "operational_status": 0, "target_state": 0,
    "comm_b": 0, "mode_ac": 0,
}


def _server_dsn(dbname: str) -> str:
    return make_dsn(DSN, dbname=dbname)


def _ensure_database() -> str | None:
    """Return None if DSN is usable, else why not (after trying to create it)."""
    try:
        psycopg2.connect(DSN, connect_timeout=3).close()
        return None
    except psycopg2.OperationalError as e:
        first = str(e).strip().splitlines()[0]
    try:
        admin = psycopg2.connect(_server_dsn("postgres"), connect_timeout=3)
    except psycopg2.OperationalError:
        return f"no PostgreSQL server for {DSN}: {first}"
    try:
        admin.autocommit = True
        admin.cursor().execute(f'CREATE DATABASE "{parse_dsn(DSN)["dbname"]}"')
    except psycopg2.Error as e:
        return f"cannot create the test database: {e}"
    finally:
        admin.close()
    return None


@pytest.fixture(scope="session")
def server():
    why = _ensure_database()
    if why:
        pytest.skip(why)
    return DSN


@pytest.fixture
def db(server):
    """An empty database (adsb schema dropped)."""
    conn = psycopg2.connect(server)
    conn.autocommit = True
    conn.cursor().execute("DROP SCHEMA IF EXISTS adsb CASCADE")
    conn.close()
    return server


def _convert(encounter, tmp_path_factory, name, *args):
    d, _ = encounter
    out = tmp_path_factory.mktemp(name) / "pq"
    subprocess.run([os.path.join(BUILD, "beast2parquet"), str(d / "enc.beast"), "-o", str(out),
                    "--receiver", "40.04,-88.28", *args], check=True, capture_output=True)
    return str(out)


@pytest.fixture(scope="session")
def cap_a(encounter):
    return str(encounter[0] / "pq")   # msg_id 1..25240, 15:36-15:46 UTC


@pytest.fixture(scope="session")
def cap_b(encounter, tmp_path_factory):
    """The same flights an hour later, converted as the next capture."""
    return _convert(encounter, tmp_path_factory, "enc_b", "--start", "2026-11-19T16:36:00Z", "--id-offset", "25240")


@pytest.fixture(scope="session")
def cap_overlap(encounter, tmp_path_factory):
    """A different capture whose msg_id range (101..25340) collides with cap_a."""
    return _convert(encounter, tmp_path_factory, "enc_x", "--start", "2026-11-19T18:00:00Z", "--id-offset", "100")


def run(capsys, *args) -> tuple[int, str, str]:
    rc = L.main([str(x) for x in args])
    out = capsys.readouterr()
    return rc, out.out, out.err


def query(dsn, sql, params=None):
    conn = psycopg2.connect(dsn)
    try:
        cur = conn.cursor()
        cur.execute(sql, params)
        rows = cur.fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def counts(dsn) -> dict:
    return {t: query(dsn, f"SELECT count(*) FROM adsb.{t}")[0][0] for t in TABLES}


def snapshot(dsn) -> dict:
    """Everything a load can change, independent of capture_id numbering."""
    if not query(dsn, "SELECT to_regclass('adsb.capture') IS NOT NULL")[0][0]:
        return {}
    return {
        "counts": counts(dsn),
        "aircraft": query(dsn, "SELECT * FROM adsb.aircraft ORDER BY icao"),
        "captures": query(dsn, "SELECT source_file, first_msg_id, last_msg_id, start_time, end_time "
                               "FROM adsb.capture ORDER BY first_msg_id"),
        "summaries": query(dsn, "SELECT c.first_msg_id, ca.icao, ca.n_messages FROM adsb.capture_aircraft ca "
                                "JOIN adsb.capture c USING (capture_id) ORDER BY 1, 2"),
        "msg_ids": query(dsn, "SELECT min(msg_id), max(msg_id), sum(msg_id) FROM adsb.messages"),
    }


def load(capsys, dsn, cap, *extra):
    rc, out, err = run(capsys, cap, "--init", "--dsn", dsn, *extra)
    assert rc == 0, out + err
    return out


# ---------------------------------------------------------------- loading

def test_fresh_load_exact_counts(db, cap_a, capsys):
    out = load(capsys, db, cap_a, "--note", "scripted")
    assert counts(db) == ENCOUNTER_ROWS
    # the per-table progress lines and the summary
    assert "  messages                 25,240" in out and "rows/s" in out
    assert "loaded in" in out and "post-load (foreign keys, indexes, ANALYZE)" in out
    assert "capture 1: msg_id 1..25240" in out and "8 aircraft (8 new)" in out
    # aircraft rows are exactly beast2parquet's
    cols = ["icao", "icao_hex", "n_messages", "n_positions", "callsign", "category", "adsb_version", "non_icao"]
    want = sorted(tuple(r.values()) for r in
                  pq.read_table(os.path.join(cap_a, "aircraft.parquet"), columns=cols).to_pylist())
    assert query(db, f"SELECT {', '.join(cols)} FROM adsb.aircraft ORDER BY icao") == want
    assert query(db, "SELECT first_msg_id, last_msg_id, notes, end_time - start_time FROM adsb.capture") == [
        (1, 25240, "scripted", query(db, "SELECT max(t) - min(t) FROM adsb.messages")[0][0])]


def test_second_load_is_skipped(db, cap_a, capsys):
    load(capsys, db, cap_a)
    before = snapshot(db)
    out = load(capsys, db, cap_a)
    assert "already loaded as capture 1" in out and "skipped" in out
    assert snapshot(db) == before   # in particular aircraft.n_messages is not doubled


def test_replace_gives_identical_counts_and_aircraft(db, cap_a, capsys):
    load(capsys, db, cap_a)
    before = snapshot(db)
    out = load(capsys, db, cap_a, "--replace")
    assert "replacing capture 1: deleted 25,240 messages and 25,240 per-kind rows" in out
    assert snapshot(db) == before
    assert query(db, "SELECT capture_id FROM adsb.capture") == [(2,)]


def test_replace_of_large_range_drops_and_restores_foreign_keys(db, cap_a, capsys, monkeypatch):
    fks = "SELECT count(*) FROM pg_constraint WHERE contype = 'f' AND conname LIKE '%%_msg_fk'"
    load(capsys, db, cap_a)
    assert query(db, fks) == [(12,)]
    before = snapshot(db)
    monkeypatch.setattr(L, "FK_DROP_THRESHOLD", 0)
    out = load(capsys, db, cap_a, "--replace")
    assert "per-kind foreign keys dropped" in out
    assert snapshot(db) == before and query(db, fks) == [(12,)]


def test_two_captures_merge_aircraft_in_any_order(db, cap_a, cap_b, capsys):
    load(capsys, db, cap_a)
    one = {r[0]: r for r in query(db, "SELECT icao, first_seen, last_seen, n_messages, n_positions, callsign "
                                      "FROM adsb.aircraft")}
    out = load(capsys, db, cap_b)
    assert "capture 2: msg_id 25241..50480" in out and "(0 new)" in out
    assert counts(db) == {t: 2 * n if t != "aircraft" else n for t, n in ENCOUNTER_ROWS.items()}
    for icao, first, last, n_msg, n_pos, cs in query(
            db, "SELECT icao, first_seen, last_seen, n_messages, n_positions, callsign FROM adsb.aircraft"):
        _, first1, last1, n_msg1, n_pos1, cs1 = one[icao]
        assert first == first1 and (last - last1).total_seconds() == 3600
        assert n_msg == 2 * n_msg1 and n_pos == 2 * n_pos1 and cs == cs1
    a_then_b = snapshot(db)

    # replacing one of two captures rebuilds the totals from both summaries
    load(capsys, db, cap_a, "--replace")
    assert snapshot(db) == a_then_b

    # loading in the other order gives the same database
    load(capsys, db, cap_b, "--reset")
    load(capsys, db, cap_a)
    assert snapshot(db) == a_then_b


def test_overlapping_range_aborts(db, cap_a, cap_overlap, capsys):
    load(capsys, db, cap_a)
    before = snapshot(db)
    for extra in ([], ["--replace"]):
        rc, _, err = run(capsys, cap_overlap, "--dsn", db, *extra)
        assert rc == 1
        assert "msg_id range 101..25340" in err and "overlaps a different capture: capture 1" in err
        assert "--id-offset 25240" in err
        assert snapshot(db) == before


def test_longer_version_of_a_loaded_capture_is_not_skipped(db, encounter, cap_a, capsys, tmp_path_factory):
    part = _convert(encounter, tmp_path_factory, "enc_part", "--start", "2026-11-19T15:36:00Z", "--hours", "0.05")
    load(capsys, db, cap_a)
    whole = snapshot(db)
    for exclude in ([], ["--exclude-df", "0,4,11,16"]):
        load(capsys, db, part, "--reset", *exclude)
        before = snapshot(db)
        assert 0 < before["counts"]["messages"] < 25240
        rc, out, _ = run(capsys, cap_a, "--dsn", db, "--dry-run")
        assert rc == 0 and "PARTLY LOADED" in out
        rc, _, err = run(capsys, cap_a, "--dsn", db)
        assert rc == 1 and "only part of" in err and "--replace" in err
        assert snapshot(db) == before
        load(capsys, db, cap_a, "--replace")
        assert snapshot(db) == whole


def test_old_row_of_an_exclude_df_load_is_still_the_same_capture(db, tmp_path, cap_a, capsys):
    # End the capture on a DF11, which --exclude-df drops. Older loaders recorded the
    # last message loaded, not the last in the Parquet file.
    m = pq.read_table(os.path.join(cap_a, "messages.parquet"), columns=["msg_id", "df"]).to_pydict()
    last = max(i for i, df in zip(m["msg_id"], m["df"]) if df == 11)
    loaded = max(i for i, df in zip(m["msg_id"], m["df"]) if i < last and df not in (0, 4, 11, 16))
    for f in os.listdir(cap_a):
        t = pq.read_table(os.path.join(cap_a, f))
        if "msg_id" in t.column_names:
            t = t.slice(0, sum(i <= last for i in t["msg_id"].to_pylist()))
        pq.write_table(t, tmp_path / f)
    load(capsys, db, tmp_path, "--exclude-df", "0,4,11,16")
    query(db, "UPDATE adsb.capture SET last_msg_id = %s, end_time = (SELECT max(t) FROM adsb.messages) RETURNING 1",
          (loaded,))
    assert "already loaded as capture 1" in load(capsys, db, tmp_path, "--exclude-df", "0,4,11,16")


def test_messages_without_capture_row_abort(db, cap_a, capsys):
    load(capsys, db, cap_a)
    query(db, "DELETE FROM adsb.capture RETURNING 1")
    rc, _, err = run(capsys, cap_a, "--dsn", db)
    assert rc == 1 and "25,240 messages that no capture row accounts for" in err


def test_exclude_df_filters_children(db, cap_a, capsys):
    out = load(capsys, db, cap_a, "--exclude-df", "0,4,11,16")
    assert "(5,600 skipped: DF 0,4,11,16)" in out
    want = dict(ENCOUNTER_ROWS, messages=25240 - 1400 - 4200, altitude_reply=0, all_call=0)
    assert counts(db) == want
    assert query(db, "SELECT count(*) FROM adsb.messages WHERE df IN (0, 4, 11, 16)") == [(0,)]
    # aircraft keep beast2parquet's totals, which count every message received
    assert query(db, "SELECT sum(n_messages) FROM adsb.aircraft") == [(25240,)]


def test_empty_capture_is_a_no_op(db, tmp_path, cap_a, capsys):
    for f in os.listdir(cap_a):
        t = pq.read_table(os.path.join(cap_a, f))
        pq.write_table(t.slice(0, 0), tmp_path / f)
    rc, out, _ = run(capsys, tmp_path, "--init", "--dsn", db)
    assert rc == 0 and "no messages; nothing to load" in out


# ---------------------------------------------------------------- dry run

def test_dry_run_writes_nothing(db, cap_a, cap_overlap, capsys):
    rc, out, _ = run(capsys, cap_a, "--dsn", db, "--dry-run", "--init")
    assert rc == 0
    assert "msg_id     1..25240 (25,240 ids)" in out and "2026-11-19 15:36:00 .. 2026-11-19 15:45:59 UTC" in out
    assert "no adsb schema yet: --init would create it (version 2)" in out
    assert "  messages                 25,240" in out and "  all_call                  4,200" in out
    assert snapshot(db) == {}   # not even the schema was created

    load(capsys, db, cap_a)
    before = snapshot(db)
    rc, out, _ = run(capsys, cap_a, "--dsn", db, "--dry-run", "--exclude-df", "0,4,11,16")
    assert "already loaded as capture 1" in out and "would be skipped" in out
    assert "  messages                 19,640" in out and "  altitude_reply                0" in out
    rc, out, _ = run(capsys, cap_overlap, "--dsn", db, "--dry-run")
    assert "CONFLICT" in out and "--id-offset 25240" in out
    rc, out, _ = run(capsys, cap_a, "--dsn", db, "--dry-run", "--replace")
    assert "would be deleted and loaded again" in out
    assert snapshot(db) == before


def test_dry_run_without_server(cap_a, capsys):
    rc, out, _ = run(capsys, cap_a, "--dsn", "postgresql://nobody@127.0.0.1:1/none", "--dry-run")
    assert rc == 0 and "cannot connect" in out and "  messages                 25,240" in out


# ---------------------------------------------------------------- atomicity

class Boom(RuntimeError):
    pass


def _fail_on(table, monkeypatch):
    real = L.copy_table

    def copy_table(cur, path, name, *args, **kw):
        if name == table:
            raise Boom(f"injected failure while loading {table}")
        return real(cur, path, name, *args, **kw)

    monkeypatch.setattr(L, "copy_table", copy_table)


@pytest.mark.parametrize("extra", [[], ["--replace"]])
def test_failure_mid_load_leaves_database_unchanged(db, cap_a, cap_b, capsys, monkeypatch, extra):
    load(capsys, db, cap_a)
    before = snapshot(db)
    _fail_on("velocity", monkeypatch)   # after aircraft, messages and three per-kind tables
    target = cap_a if extra else cap_b
    with pytest.raises(Boom):
        L.main([target, "--dsn", db, *extra])
    assert snapshot(db) == before


def test_failure_in_first_load_leaves_no_rows(db, cap_a, capsys, monkeypatch):
    _fail_on("identity_reply", monkeypatch)
    with pytest.raises(Boom):
        L.main([cap_a, "--init", "--dsn", db])
    # the schema (committed on its own) exists, but holds nothing
    assert counts(db) == dict.fromkeys(TABLES, 0)
    assert query(db, "SELECT count(*) FROM adsb.capture") == [(0,)]


# ---------------------------------------------------------------- schema

def test_views_return_rows(db, cap_a, capsys):
    load(capsys, db, cap_a)
    # 8389 globally + 4 locally resolved airborne positions
    assert query(db, "SELECT count(*) FROM adsb.positions") == [(8393,)]
    assert query(db, "SELECT count(*) FROM adsb.velocities") == [(8400,)]
    flights = query(db, "SELECT icao_hex, callsign, n_ident FROM adsb.flights ORDER BY icao_hex")
    assert [f[1] for f in flights] == [f"AAA00{i}" for i in range(1, 8)]
    assert sum(f[2] for f in flights) == 840


def test_post_load_is_idempotent(db, cap_a, capsys):
    load(capsys, db, cap_a)
    objects = ("SELECT conname FROM pg_constraint WHERE connamespace = 'adsb'::regnamespace "
               "UNION ALL SELECT indexname FROM pg_indexes WHERE schemaname = 'adsb' ORDER BY 1")
    before = query(db, objects)
    assert ("messages_icao_fk",) in before and ("messages_t_brin",) in before
    conn = psycopg2.connect(db)
    conn.autocommit = True
    with open(os.path.join(ROOT, "db", "post_load.sql")) as f:
        sql = f.read()
    conn.cursor().execute(sql)
    conn.cursor().execute(sql)
    conn.close()
    assert query(db, objects) == before


def test_loader_refuses_outdated_schema_without_init(db, cap_a, capsys):
    rc, _, err = run(capsys, cap_a, "--dsn", db)
    assert rc == 1 and "database schema version 0, loader expects 2" in err and "--init" in err
    conn = psycopg2.connect(db)
    with open(os.path.join(ROOT, "db", "migrations", "0001_initial.sql")) as f:
        conn.cursor().execute(f.read())
    conn.commit()
    conn.close()
    rc, _, err = run(capsys, cap_a, "--dsn", db)
    assert rc == 1 and "needs upgrading" in err


def test_migrate_is_repeatable(db):
    conn = psycopg2.connect(db)
    try:
        assert migrate.migrate(conn, log=lambda _: None) == [1, 2]
        assert migrate.migrate(conn, log=lambda _: None) == []
        assert migrate.current_version(conn.cursor()) == 2 == migrate.latest()
    finally:
        conn.close()


def _legacy_database(dsn, cap, captures):
    """A database as the previous loader left it: schema.sql v1, no schema_version.

    captures: (first_msg_id, last_msg_id) per capture row; aircraft holds the
    capture's aircraft.parquet rows (no messages are needed for these tests).
    """
    conn = psycopg2.connect(dsn)
    cur = conn.cursor()
    with open(os.path.join(ROOT, "db", "migrations", "0001_initial.sql")) as f:
        cur.execute(f.read())
    c = L.Capture.read(cap)
    for lo, hi in captures:
        cur.execute("INSERT INTO adsb.capture (source_file, first_msg_id, last_msg_id, start_time, end_time) "
                    "VALUES (%s, %s, %s, %s, %s)", (c.path, lo, hi, c.t_min, c.t_max))
    ac = pq.read_table(os.path.join(cap, "aircraft.parquet")).to_pylist()
    cols = list(ac[0])
    cur.executemany(f"INSERT INTO adsb.aircraft ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                    [tuple(r.values()) for r in ac])
    conn.commit()
    conn.close()


def test_migrations_adopt_legacy_database(db, cap_a, capsys):
    _legacy_database(db, cap_a, [(1, 25240)])
    out = load(capsys, db, cap_a, "--dry-run")
    assert "schema version 0 of 2; --init would apply 0001_initial, 0002_capture_aircraft" in out
    out = load(capsys, db, cap_a)   # --init migrates, then recognises the capture
    assert "applied migration 0002_capture_aircraft" in out and "already loaded as capture 1" in out
    assert query(db, "SELECT capture_id, count(*), sum(n_messages) FROM adsb.capture_aircraft GROUP BY 1") == [
        (1, 8, 25240)]


def test_replace_refused_for_legacy_capture_among_several(db, cap_a, capsys):
    _legacy_database(db, cap_a, [(1, 25240), (25241, 50480)])
    load(capsys, db, cap_a)   # migrate
    rc, _, err = run(capsys, cap_a, "--dsn", db, "--replace")
    assert rc == 1 and "loaded before per-capture aircraft summaries existed" in err


def _schema_description(dsn) -> dict:
    return {
        "columns": query(dsn, """
            SELECT table_name, ordinal_position, column_name, data_type, udt_name,
                   character_maximum_length, is_nullable, column_default
            FROM information_schema.columns WHERE table_schema = 'adsb' ORDER BY 1, 2"""),
        "constraints": query(dsn, """
            SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
            FROM pg_constraint WHERE connamespace = 'adsb'::regnamespace ORDER BY 1, 2"""),
        "indexes": query(dsn, "SELECT tablename, indexname, indexdef FROM pg_indexes "
                              "WHERE schemaname = 'adsb' ORDER BY 1, 2"),
        "views": query(dsn, "SELECT viewname, definition FROM pg_views WHERE schemaname = 'adsb' ORDER BY 1"),
        "enums": query(dsn, """
            SELECT t.typname, e.enumsortorder, e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid
            WHERE t.typnamespace = 'adsb'::regnamespace ORDER BY 1, 2"""),
    }


def test_migrations_match_schema_sql(server):
    """Two fresh databases, one from db/schema.sql, one from the migrations: identical schemas."""
    base = parse_dsn(server)["dbname"]
    names = {"ref": f"{base}_ref", "mig": f"{base}_mig"}
    admin = psycopg2.connect(_server_dsn("postgres"))
    admin.autocommit = True
    try:
        for n in names.values():
            admin.cursor().execute(f'DROP DATABASE IF EXISTS "{n}"')
            admin.cursor().execute(f'CREATE DATABASE "{n}"')
    except psycopg2.Error as e:
        admin.close()
        pytest.skip(f"cannot create databases: {e}")
    try:
        ref, mig = (_server_dsn(names[k]) for k in ("ref", "mig"))
        conn = psycopg2.connect(ref)
        with open(os.path.join(ROOT, "db", "schema.sql")) as f:
            conn.cursor().execute(f.read())
        conn.commit()
        conn.close()
        conn = psycopg2.connect(mig)
        migrate.migrate(conn, log=lambda _: None)
        conn.close()
        a, b = _schema_description(ref), _schema_description(mig)
        assert len(a["columns"]) > 100 and len(a["views"]) == 3
        for k in a:
            assert a[k] == b[k], k
    finally:
        for n in names.values():
            admin.cursor().execute(f'DROP DATABASE IF EXISTS "{n}"')
        admin.close()


def test_command_line_as_used_by_pi_ingest(db, cap_a):
    """live/pi_ingest.py and tools/run_pipeline.sh run the loader as a script with these flags."""
    cmd = [sys.executable, os.path.join(ROOT, "db", "load_parquet.py"), cap_a, "--init", "--dsn", db,
           "--note", "live 20261119T1536", "--exclude-df", "0,4,11,16"]
    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    assert "loaded in" in r.stdout and "post-load" in r.stdout
    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert r.returncode == 0 and "already loaded" in r.stdout
    assert query(db, "SELECT count(*), min(notes) FROM adsb.capture") == [(1, "live 20261119T1536")]


def test_migrate_command_line(db):
    exe = [sys.executable, os.path.join(ROOT, "db", "migrate.py"), "--dsn", db]
    r = subprocess.run([*exe, "--status"], capture_output=True, text=True, check=True)
    assert r.stdout.splitlines() == ["schema version 0 of 2", "  pending: 0001_initial",
                                     "  pending: 0002_capture_aircraft"]
    r = subprocess.run(exe, capture_output=True, text=True, check=True)
    assert "applied migration 0002_capture_aircraft" in r.stdout
    r = subprocess.run(exe, capture_output=True, text=True, check=True)
    assert r.stdout.strip() == "schema is up to date (version 2)"
