#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Step 0b: pull sample types, assays and their links from NExtSEEK into context/.

    uv run --script scripts/definitions.py [--project-root DIR]

One GET of /nextseek_api/definitions/export/ with the NExtSEEK login the other
scripts use (.env). NEXTSEEK_BASE_URL changes the server (default production).
The pipeline and schema scripts read the three files this writes, saying the date.

Each pull is recorded in context/definitions_pull.json; readers say when and
where from, and refuse files with no record (hand copies of any age). If the
server cannot be reached, the last pull stays and is announced NOT LIVE; with
none, or on a rejected login or an unexpected answer, this stops. Standard
library only, so every reader can import it.
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _config import DEFAULT_BASE_URL, find_project_root, load_dotenv  # noqa: E402

EXPORT_PATH = "/nextseek_api/definitions/export/"
TIMEOUT_S = 150  # the server allows itself 120 s for its graph read
CATALOGS = ("sampletypes_db.json", "assays_db.json", "neo4j_assay-sample-conn.json")
RECORD = "definitions_pull.json"  # written by pull(), last

# The export holds table rows; these are the file shapes the readers know.
# Copied from NExtSEEK scripts/context_gen.py (_export_sampletype, _export_assay).
SAMPLETYPE_FIELDS = {
    "ID": "sampletype_id",
    "SampleType": "sample_type",
    "Name": "name",
    "Description": "description",
    "Tags": "Tags",
    "Required Metadata": "required_metadata",
    "Standard Metadata": "standard_metadata",
    "Possible Metadata Fields": "possible_metadata_fields",
    "Clade": "clade",
    "SampleType File Link": "sampletype_file_link",
    "Associated Assay Parents": "associated_assay_parents",
    "Associated Assay Children": "associated_assay_children",
    "Parent_SampleTypes": "parent_sampletypes",
    "Child_SampleTypes": "child_sampletypes",
}
ASSAY_FIELDS = {
    "Name": "assay_name",
    "Description": "Description",
    "Tags": "Tags",
    "Alternative Assay Names": "Alternative_Assay_Names",
    "Required Parent Sample Types": "Required_Parent_Sample_Types",
    "Optional Parent Sample Types": "Optional_Parent_Sample_Types",
    "Children Sample Types": "Children_Sample_Types",
    "Parent Clade Type": "Parent_Clade_Type",
    "Child Clade Type": "Child_Clade_Type",
    "AssaySheet Link": "AssaySheet_Link",
    "AssociatedRepository": "AssociatedRepository",
    "Critical Attributes": "Critical_Attributes",
    "Protocols_Phrases": "Protocols_Phrases",
    "Protocols_UIDs": "Protocols_UIDs",
    "Internal Assay ID": "internal_assay_id",
}
LINK_FIELDS = ("assay", "parent_type", "child_type")


class DefinitionsError(SystemExit):
    """Stops a script with a plain message and no traceback."""


class _Unreachable(Exception):
    pass


def _say(message: str) -> None:
    print(message, file=sys.stderr)


def _download(base_url: str) -> dict:
    user = os.environ.get("NEXTSEEK_USERNAME")
    password = os.environ.get("NEXTSEEK_PASSWORD")
    token = os.environ.get("NEXTSEEK_TOKEN")
    if user and password:
        auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    elif token:
        auth = f"Token {token}"
    else:
        raise DefinitionsError(
            "error: no NExtSEEK login. Put NEXTSEEK_USERNAME and NEXTSEEK_PASSWORD "
            "in this folder's .env (or set NEXTSEEK_TOKEN).")
    request = urllib.request.Request(
        base_url + EXPORT_PATH,
        headers={"Accept": "application/json", "User-Agent": "dmac-curation"})
    request.add_unredirected_header("Authorization", auth)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise DefinitionsError(
                f"error: {base_url} refused the login (HTTP {exc.code}). "
                "Check NEXTSEEK_USERNAME and NEXTSEEK_PASSWORD.") from None
        if exc.code < 500:
            raise DefinitionsError(
                f"error: {base_url}{EXPORT_PATH} answered HTTP {exc.code}. "
                "Is NEXTSEEK_BASE_URL a NExtSEEK server with a definitions export?") from None
        raise _Unreachable(f"HTTP {exc.code}") from None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise _Unreachable(str(exc)) from None


def _fill_blank_rows(types: list[dict], attributes: list[dict]) -> list[str]:
    """Give a definition row with no field lists its type's attributes.

    The server derives those lists into the row, and where that step is off a new
    type has none although its attributes exist. Without this, QA would require
    nothing of it. Returns the types filled.
    """
    fields = defaultdict(list)
    for a in attributes:
        fields[a["sample_type"]].append(a)
    filled = []
    for t in types:
        mine = fields.get(t["SampleType"])
        if not mine or t["Required Metadata"] or t["Standard Metadata"] or t["Possible Metadata Fields"]:
            continue
        t["Required Metadata"] = ", ".join(a["title"] for a in mine if a["required"]) or None
        t["Possible Metadata Fields"] = ", ".join(a["title"] for a in mine if not a["required"]) or None
        filled.append(t["SampleType"])
    return filled


def _convert(export: dict, base_url: str) -> dict[str, object]:
    """Filename -> content. A missing or empty block stops rather than blanking a catalog."""
    try:
        types = [{k: row[c] for k, c in SAMPLETYPE_FIELDS.items()} for row in export["sample_types"]]
        assays = [{k: row[c] for k, c in ASSAY_FIELDS.items()} for row in export["assays"]]
        links = [{k: row[k] for k in LINK_FIELDS} for row in export["connections"]]
        filled = _fill_blank_rows(types, export["attributes"])
        exported_at = export["exported_at"]
    except (KeyError, TypeError) as exc:
        types = assays = links = []
        exported_at = None
        missing = f" (no {exc})"
    else:
        missing = ""
    if not (types and assays and links):
        raise DefinitionsError(
            f"error: unexpected definitions export from {base_url}{missing}. Nothing was changed.")
    if filled:
        _say(f"definitions: {len(filled)} sample types have no field lists in their definition "
             f"row; taken from their attributes: {', '.join(filled)}")
    return dict(zip(CATALOGS, (types, assays,
                               {"fetched_at": exported_at, "connections": links})))


def _write(path: Path, content: object) -> None:
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    part.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    os.replace(part, path)


def _pulled(context_dir: Path) -> str | None:
    """"2026-12-23 12:34 from <server>" for a complete pull in context_dir, else None."""
    record = context_dir / RECORD
    if not all(p.is_file() for p in (record, *(context_dir / n for n in CATALOGS))):
        return None
    info = json.loads(record.read_text(encoding="utf-8"))
    when = datetime.fromisoformat(info["pulled"]).astimezone()
    return f"{when:%Y-%m-%d %H:%M %Z} from {info['server']}"


def pull(context_dir: Path) -> None:
    """Download the three catalogs into context_dir."""
    load_dotenv()
    base_url = (os.environ.get("NEXTSEEK_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    try:
        export = _download(base_url)
    except _Unreachable as exc:
        last = _pulled(context_dir)
        if last is None:
            raise DefinitionsError(
                f"error: could not reach {base_url} ({exc}), and {context_dir} has no "
                "earlier pull to fall back on.") from None
        _say(f"NOT LIVE: could not reach {base_url} ({exc}). "
             f"Keeping the definitions pulled {last}.")
        return
    catalogs = _convert(export, base_url)
    context_dir.mkdir(parents=True, exist_ok=True)
    for name, content in catalogs.items():
        _write(context_dir / name, content)
    _write(context_dir / RECORD,
           {"server": base_url, "exported_at": export["exported_at"],
            "pulled": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    types, assays, links = catalogs.values()
    _say(f"definitions: live from {base_url} ({len(types)} sample types, "
         f"{len(assays)} assays, {len(links['connections'])} links)")


@lru_cache(maxsize=None)
def _announce(context_dir: Path, pulled: str) -> None:
    _say(f"definitions: pulled {pulled}")


def catalog_path(name: str, context_dir: Path | None = None) -> Path:
    """One pulled catalog in the project's context/, saying how old it is."""
    context_dir = Path(context_dir or find_project_root() / "context")
    pulled = _pulled(context_dir)
    if pulled is None:
        raise DefinitionsError(
            f"error: no pulled definitions in {context_dir}. Run /curate-definitions first.")
    _announce(context_dir, pulled)
    return context_dir / name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project-root", type=Path, default=None,
                        help="Curation project (default: nearest lockfile above, else cwd)")
    args = parser.parse_args(argv)
    context_dir = Path(args.project_root or find_project_root()) / "context"
    pull(context_dir)
    for name in CATALOGS:
        print(context_dir / name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
