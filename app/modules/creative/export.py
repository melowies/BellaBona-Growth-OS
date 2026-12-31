"""Copies finished creatives with readable names into one folder, with a table that opens in Excel."""

from __future__ import annotations

import csv
import io
import shutil
import tempfile
import threading
from collections.abc import Sequence
from pathlib import Path

from app.core.errors import ConflictError
from app.db.models import CreativeAsset
from app.db.models.enums import CreativeAssetStatus
from app.modules.creative.service import DONE, PASSED, CreativeService, texts_of

LIST_FILE = "creatives.csv"
_EXPORT_LOCK = threading.Lock()
_COLUMNS = {
    "en": ("No.", "Folder", "Persona", "Angle", "Hook", "Format", "Language", "Headline", "Line below", "Text of the advert", "Advert headline",
           "Facts", "Text source", "Checks", "Decision", "Impressions", "Clicks", "Leads", "Figures"),
    "de": ("Nr.", "Ordner", "Persona", "Idee", "Einstieg", "Format", "Sprache", "Überschrift", "Zeile darunter", "Text der Anzeige", "Titel der Anzeige",
           "Fakten", "Herkunft des Textes", "Prüfungen", "Entscheidung", "Impressionen", "Klicks", "Leads", "Zahlen"),
}
_WORDS = {
    "en": {"model": "local model", "prepared": "prepared text", "passed": "passed", "rejected": "not passed", "sample": "sample figures", "genuine": "entered",
           "in_review": "open", "approved": "approved"},
    "de": {"model": "lokales Modell", "prepared": "vorbereiteter Text", "passed": "bestanden", "rejected": "nicht bestanden", "sample": "Beispielzahlen",
           "genuine": "eingetragen", "in_review": "offen", "approved": "freigegeben"},
}


def table(assets: Sequence[CreativeAsset], language: str) -> str:
    """The content of the table, in the language of the creatives."""
    words, out = _WORDS[language], io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(_COLUMNS[language])
    for number, a in enumerate(assets, 1):
        text = texts_of(a.content_text)
        row = [number, folder_name(number, a), a.brief.persona_key, a.brief.angle_key, a.brief.hook_key, a.brief.format_key, a.brief.language,
               text.get("headline"), text.get("subline"), text.get("primary_text"), text.get("ad_headline"),
               " | ".join(f["title"] for f in text.get("facts", [])), words.get(a.copy_source or "", ""), words.get(a.check_status or "", ""),
               words.get(a.status.value, a.status.value), a.impressions, a.clicks, a.leads,
               "" if a.impressions is None else words["sample" if a.figures_simulated else "genuine"]]
        # A cell that starts like a formula would be run by Excel.
        writer.writerow([f"'{v}" if isinstance(v, str) and v and v[0] in "=+-@\t" else v for v in row])
    return "\ufeff" + out.getvalue()


def folder_name(number: int, asset: CreativeAsset) -> str:
    return f"{number:02d}_{asset.brief.format_key}_{asset.brief.angle_key}_{asset.brief.hook_key}"


def export(service: CreativeService, assets: Sequence[CreativeAsset], target: Path, language: str) -> int:
    with _EXPORT_LOCK:
        return _export(service, assets, target, language)


def _export(service: CreativeService, assets: Sequence[CreativeAsset], target: Path, language: str) -> int:
    """Writes `target` new. Only finished creatives that passed every check and were not rejected."""
    ready = [a for a in assets if a.render_state == DONE and a.check_status == PASSED and a.status is not CreativeAssetStatus.REJECTED]
    if not ready:
        raise ConflictError("There is no finished creative to export")
    # Written next to the old folder and exchanged at the end, so a failed export leaves the old one complete.
    target.parent.mkdir(parents=True, exist_ok=True)
    fresh = Path(tempfile.mkdtemp(prefix=target.name + ".", dir=target.parent))
    backup = fresh.with_name(fresh.name + ".previous")
    try:
        _write(service, ready, fresh, language)
        if target.exists():
            target.rename(backup)
        try:
            fresh.rename(target)
        except OSError:
            if backup.exists():
                backup.rename(target)
            raise
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    shutil.rmtree(backup, ignore_errors=True)
    return len(ready)


def _write(service: CreativeService, ready: Sequence[CreativeAsset], fresh: Path, language: str) -> None:
    for number, asset in enumerate(ready, 1):
        folder = fresh / folder_name(number, asset)
        folder.mkdir(parents=True)
        for file in asset.files or []:
            shutil.copy2(service.folder(asset.id) / file["name"], folder / file["name"])
    (fresh / LIST_FILE).write_text(table(ready, language), encoding="utf-8", newline="")
