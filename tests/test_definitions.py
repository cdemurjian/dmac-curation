"""/curate-definitions pulls sample types, assays and links into the project's context/.

tests/fixtures/definitions_export.json is a real GET of nextseek.mit.edu's
/nextseek_api/definitions/export/ (2026-12-23), trimmed to a few rows per block.
Each test serves it from a local stub, so the real urllib path runs.
"""
import base64
import json
import subprocess
import sys
import threading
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


@pytest.fixture
def bundled_definitions():
    """Overrides the conftest stand-in: these tests run the real reader."""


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
def server(monkeypatch, curation_project):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    srv.status, srv.body, srv.seen = 200, FIXTURE, []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.chdir(curation_project)
    monkeypatch.setenv("NEXTSEEK_BASE_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv("NEXTSEEK_USERNAME", "curator")
    monkeypatch.setenv("NEXTSEEK_PASSWORD", "secret")
    definitions._announce.cache_clear()
    yield srv
    srv.shutdown()


@pytest.fixture
def pulled(server, curation_project):
    definitions.pull(curation_project / "context")
    return curation_project / "context"


def _go_offline(srv):
    srv.shutdown()
    srv.server_close()


def _files(context):
    return {n: (context / n).read_text() for n in definitions.CATALOGS}


def test_pull_writes_the_three_files_in_the_bundled_shape(server, curation_project, capsys):
    pulled = curation_project / "context"
    definitions.pull(pulled)
    for name in definitions.CATALOGS:
        got = json.loads((pulled / name).read_text())
        bundled = json.loads((REPO / "context" / name).read_text())
        if isinstance(bundled, list):
            assert set(got[0]) == set(bundled[0]), name
        else:
            assert set(got["connections"][0]) == set(bundled["connections"][0])
    assert server.seen == [("/nextseek_api/definitions/export/",
                            "Basic " + base64.b64encode(b"curator:secret").decode())]
    assert "live from" in capsys.readouterr().err


@pytest.mark.parametrize("down", ["refused", "502"])
def test_unreachable_keeps_the_last_pull_and_says_so(server, pulled, capsys, down):
    before = _files(pulled)
    if down == "refused":
        _go_offline(server)
    else:
        server.status, server.body = 502, b"{}"
    capsys.readouterr()
    definitions.pull(pulled)
    assert _files(pulled) == before
    err = capsys.readouterr().err
    assert "NOT LIVE" in err and "pulled 20" in err


def test_unreachable_with_nothing_pulled_is_a_plain_error(server, curation_project):
    _go_offline(server)
    with pytest.raises(definitions.DefinitionsError, match="could not reach"):
        definitions.pull(curation_project / "context")


@pytest.mark.parametrize("status,body,expect", [
    (401, b"{}", "login"),
    (404, b"{}", "404"),
    (200, b'{"sample_types": [], "assays": [], "connections": []}', "unexpected"),
    (200, b'{"data": 1}', "unexpected"),
])
def test_a_refusal_or_a_wrong_answer_stops_and_writes_nothing(server, pulled, status, body, expect):
    before = _files(pulled)
    server.status, server.body = status, body
    with pytest.raises(definitions.DefinitionsError, match=expect):
        definitions.pull(pulled)
    assert _files(pulled) == before


def test_no_login_is_a_plain_error(server, curation_project, monkeypatch):
    for key in ("NEXTSEEK_USERNAME", "NEXTSEEK_PASSWORD", "NEXTSEEK_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(definitions, "load_dotenv", lambda: None)
    with pytest.raises(definitions.DefinitionsError, match="NEXTSEEK_USERNAME"):
        definitions.pull(curation_project / "context")


def test_reading_before_pulling_says_what_to_run(server):
    with pytest.raises(definitions.DefinitionsError, match="/curate-definitions"):
        _common.sampletype_schema("MUS")
    assert server.seen == []


def test_a_hand_copy_with_no_record_is_refused_and_not_a_fallback(server, curation_project):
    context = curation_project / "context"
    for name in definitions.CATALOGS:
        (context / name).write_text("[]")
    with pytest.raises(definitions.DefinitionsError, match="/curate-definitions"):
        qa_flat_sheets.load_sampletype_schemas(context)
    _go_offline(server)
    with pytest.raises(definitions.DefinitionsError, match="no earlier pull"):
        definitions.pull(context)


# --- one test per reader, on the recorded response ---------------------------

def test_sampletype_schema_reads_the_pulled_file(pulled, capsys):
    rec = _common.sampletype_schema("MUS")
    assert rec["Name"] and "UID" in rec["Required Metadata"]
    assert "definitions: pulled 20" in capsys.readouterr().err


def test_a_row_with_no_field_lists_gets_them_from_its_attributes(pulled):
    """A.PCR was added on production 2026-11-29; its row's lists are empty."""
    rec = _common.sampletype_schema("A.PCR")
    assert rec["Required Metadata"] == "UID, Name, File_PrimaryData, Scientist"
    assert "Parent" in rec["Possible Metadata Fields"]
    assert rec["Standard Metadata"] is None


def test_qa_reads_the_pulled_file(pulled):
    schemas = qa_flat_sheets.load_sampletype_schemas(pulled)
    assert set(schemas) == {"TIS", "DNA", "D.SEQ", "MUS", "A.PCR"}
    assert "UID" in schemas["MUS"]["required"]


def test_field_index_reads_the_pulled_file(pulled):
    assert {t["SampleType"] for t in field_index.load_catalog()} >= {"MUS", "A.PCR"}


def test_sample_tree_reads_the_pulled_clades_and_links(pulled):
    assert tree.load_assay_clades()["DNA Extraction"] == ("Source", "Processed")
    triple = {"assay": "Tissue Collection", "parent_type": "MUS", "child_type": "TIS"}
    assert triple in tree.load_connections()
    assert "Tissue Collection" in tree.load_known_assays()


def test_the_command_line_pulls_into_the_project(server, curation_project):
    r = subprocess.run(
        ["uv", "run", "--script", str(REPO / "scripts" / "definitions.py")],
        cwd=curation_project / "files", capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == [str(curation_project / "context" / n)
                                for n in definitions.CATALOGS]
    assert "live from" in r.stderr
