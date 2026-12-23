"""Sample types, assays and links come live from NExtSEEK, and never silently stale.

tests/fixtures/definitions_export.json is a real GET of nextseek.mit.edu's
/nextseek_api/definitions/export/ (2026-12-23), trimmed to a few rows per block.
Each test serves it from a local stub, so the real urllib path runs.
"""
import base64
import json
import subprocess
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import _common  # noqa: E402
import build_sample_tree_html as tree  # noqa: E402
import definitions  # noqa: E402
import qa_flat_sheets  # noqa: E402
from schema import field_index  # noqa: E402

FIXTURE = (REPO / "tests" / "fixtures" / "definitions_export.json").read_bytes()
NAMES = ("sampletypes_db.json", "assays_db.json", "neo4j_assay-sample-conn.json")


@pytest.fixture
def bundled_definitions():
    """Overrides the conftest stand-in: these tests run the real download."""


class _Stub(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(self.server.body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(monkeypatch, tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    srv.status, srv.body, srv.seen = 200, FIXTURE, []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.url = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.chdir(tmp_path)  # no stray .env from the checkout
    monkeypatch.setenv("NEXTSEEK_BASE_URL", srv.url)
    monkeypatch.setenv("NEXTSEEK_USERNAME", "curator")
    monkeypatch.setenv("NEXTSEEK_PASSWORD", "secret")
    definitions.sync.cache_clear()
    yield srv
    srv.shutdown()
    definitions.sync.cache_clear()


def _go_offline(srv):
    srv.shutdown()
    srv.server_close()
    definitions.sync.cache_clear()


def _read(name):
    return json.loads(definitions.catalog_path(name).read_text())


def test_live_download_writes_the_three_catalogs_in_the_bundled_shape(server, capsys):
    for name in NAMES:
        got, bundled = _read(name), json.loads((REPO / "context" / name).read_text())
        if isinstance(bundled, list):
            assert set(got[0]) == set(bundled[0]), name
        else:
            assert set(got) == set(bundled)
            assert set(got["connections"][0]) == set(bundled["connections"][0])
    assert server.seen == [("/nextseek_api/definitions/export/",
                            "Basic " + base64.b64encode(b"curator:secret").decode())]
    err = capsys.readouterr().err
    assert "live from" in err and "NOT LIVE" not in err


def test_offline_uses_the_last_copy_and_says_so_with_its_date(server, capsys):
    before = _read("sampletypes_db.json")
    fetched = json.loads((definitions.catalog_path("meta.json")).read_text())["fetched_at"]
    _go_offline(server)
    capsys.readouterr()
    assert _read("sampletypes_db.json") == before
    err = capsys.readouterr().err
    assert "NOT LIVE" in err
    assert f"{datetime.fromisoformat(fetched).astimezone():%Y-%m-%d}" in err


def test_a_server_error_counts_as_unreachable(server, capsys):
    _read("assays_db.json")
    definitions.sync.cache_clear()
    server.status, server.body = 502, b'{"errors": []}'
    capsys.readouterr()
    assert _read("assays_db.json")
    assert "NOT LIVE" in capsys.readouterr().err


def test_offline_with_no_copy_is_a_plain_error(server):
    _go_offline(server)
    with pytest.raises(definitions.DefinitionsError, match="could not reach"):
        definitions.catalog_path("sampletypes_db.json")


@pytest.mark.parametrize("status,body,expect", [
    (401, b"{}", "login"),
    (404, b"{}", "404"),
    (200, b'{"sample_types": [], "assays": [], "connections": []}', "unexpected"),
    (200, b'{"data": 1}', "unexpected"),
])
def test_a_refusal_or_a_wrong_answer_stops_and_keeps_the_old_copy(server, status, body, expect):
    path = definitions.catalog_path("sampletypes_db.json")
    before = path.read_text()
    definitions.sync.cache_clear()
    server.status, server.body = status, body
    with pytest.raises(definitions.DefinitionsError, match=expect):
        definitions.catalog_path("sampletypes_db.json")
    assert path.read_text() == before


def test_no_login_is_a_plain_error(server, monkeypatch):
    for key in ("NEXTSEEK_USERNAME", "NEXTSEEK_PASSWORD", "NEXTSEEK_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(definitions, "load_dotenv", lambda: None)
    with pytest.raises(definitions.DefinitionsError, match="NEXTSEEK_USERNAME"):
        definitions.catalog_path("sampletypes_db.json")


# --- one test per reader, on the recorded response ---------------------------

def test_sampletype_schema_reads_the_live_catalog(server):
    rec = _common.sampletype_schema("MUS")
    assert rec["Name"] and "UID" in rec["Required Metadata"]


def test_a_row_with_no_field_lists_gets_them_from_its_attributes(server, capsys):
    """A.PCR was added on production 2026-11-29; its row's lists are empty."""
    rec = _common.sampletype_schema("A.PCR")
    assert rec["Required Metadata"] == "UID, Name, File_PrimaryData, Scientist"
    assert "Parent" in rec["Possible Metadata Fields"]
    assert rec["Standard Metadata"] is None
    assert "A.PCR" in capsys.readouterr().err


def test_qa_reads_the_live_catalog(server, tmp_path):
    schemas = qa_flat_sheets.load_sampletype_schemas(tmp_path / "context")
    assert set(schemas) == {"TIS", "DNA", "D.SEQ", "MUS", "A.PCR"}
    assert "UID" in schemas["MUS"]["required"]


def test_qa_announces_a_project_copy(server, tmp_path, capsys):
    (tmp_path / "context").mkdir()
    (tmp_path / "context" / "sampletypes_db.json").write_text(
        json.dumps([{"SampleType": "OLD", "Required Metadata": "UID"}]))
    assert set(qa_flat_sheets.load_sampletype_schemas(tmp_path / "context")) == {"OLD"}
    assert "NOT LIVE" in capsys.readouterr().err
    assert server.seen == []


def test_field_index_reads_the_live_catalog(server):
    assert {t["SampleType"] for t in field_index.load_catalog()} >= {"MUS", "A.PCR"}


def test_sample_tree_reads_live_clades_and_links(server):
    assert tree.load_assay_clades()["DNA Extraction"] == ("Source", "Processed")
    triple = {"assay": "Tissue Collection", "parent_type": "MUS", "child_type": "TIS"}
    assert triple in tree.load_connections()
    assert "Tissue Collection" in tree.load_known_assays()
    assert len(server.seen) == 1  # one download per process


def test_the_command_line_prints_where_the_files_are(server, tmp_path):
    r = subprocess.run(
        ["uv", "run", "--script", str(REPO / "scripts" / "definitions.py")],
        cwd=tmp_path, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr
    for name in NAMES:
        line = next(l for l in r.stdout.splitlines() if l.endswith(name))
        assert Path(line.split()[-1]).is_file()
    assert "live from" in r.stderr
