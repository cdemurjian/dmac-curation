#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Sample types, assays and their links, read live from NExtSEEK.

    uv run --script scripts/definitions.py      # download, print where the files are

One GET of /nextseek_api/definitions/export/ per process, written under
~/.cache/dmac-curation/definitions/<server>/ with the names and shapes of the
bundled context/ files. Readers call catalog_path(name).

When the server cannot be reached, the last good download is used and announced
with its date; with no download yet, this stops. A rejected login or an
unexpected answer always stops. An old copy is never used without saying so.

Server: NEXTSEEK_BASE_URL (default production). Login: NEXTSEEK_USERNAME and
NEXTSEEK_PASSWORD, or NEXTSEEK_TOKEN. From the environment or .env.
Standard library only, so every reader can import it.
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
from _config import DEFAULT_BASE_URL, load_dotenv  # noqa: E402

EXPORT_PATH = "/nextseek_api/definitions/export/"
TIMEOUT_S = 150  # the server allows itself 120 s for its graph read
CATALOGS = ("sampletypes_db.json", "assays_db.json", "neo4j_assay-sample-conn.json")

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


def _cache_dir(base_url: str) -> Path:
    root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    server = re.sub(r"[^A-Za-z0-9.-]+", "_", base_url.split("://")[-1])
    return root / "dmac-curation" / "definitions" / server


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


@lru_cache(maxsize=None)
def sync() -> Path:
    """The folder holding the three catalogs, downloaded once per process."""
    load_dotenv()
    base_url = (os.environ.get("NEXTSEEK_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    cache = _cache_dir(base_url)
    try:
        export = _download(base_url)
    except _Unreachable as exc:
        meta = cache / "meta.json"
        if not meta.is_file():
            raise DefinitionsError(
                f"error: could not reach {base_url} ({exc}), and there is no earlier "
                "download of the definitions to use.") from None
        fetched = datetime.fromisoformat(json.loads(meta.read_text(encoding="utf-8"))["fetched_at"])
        _say(f"NOT LIVE: could not reach {base_url} ({exc}). "
             f"Using the definitions downloaded {fetched.astimezone():%Y-%m-%d %H:%M %Z}.")
        return cache
    catalogs = _convert(export, base_url)
    cache.mkdir(parents=True, exist_ok=True)
    for name, content in catalogs.items():
        _write(cache / name, content)
    # Written last: a folder without meta.json is not a usable copy.
    _write(cache / "meta.json",
           {"base_url": base_url,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    types, assays, links = catalogs.values()
    _say(f"definitions: live from {base_url} ({len(types)} sample types, "
         f"{len(assays)} assays, {len(links['connections'])} links)")
    return cache


def catalog_path(name: str) -> Path:
    """Path of one live catalog, e.g. catalog_path('assays_db.json')."""
    return sync() / name


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    for name in CATALOGS:
        print(catalog_path(name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
