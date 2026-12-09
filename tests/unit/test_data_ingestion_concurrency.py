"""Regression tests for concurrent & non-blocking DataIngestionPage background tasks."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def test_csv_extractor_emits_percentage_progress(tmp_path: Path, monkeypatch):
    import engines.transformer.extractors.main as ext_mod

    csv_file = tmp_path / "big.csv"
    lines = ["id,item,price"] + [f"{i},Item_{i},{i * 1.5}" for i in range(500)]
    csv_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    monkeypatch.setenv("VAR_FILE_PATH", str(csv_file))
    monkeypatch.setattr(ext_mod, "get_extractors_root", lambda: tmp_path)

    events: list[tuple[int, int, str]] = []
    ext = ext_mod.CSVExtractor(chunk=100)
    ext.extract(progress_cb=lambda d, t, s: events.append((d, t, s)))

    assert len(events) >= 2
    last_done, last_tot, _ = events[-1]
    assert last_tot > 0 and last_done == last_tot
    assert list((tmp_path / "raw_parquets").glob("raw_*.parquet"))


def test_concurrent_process_data_and_show_data_with_progress(tmp_path: Path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    import engines.transformer.extractors.main as ext_mod
    from frontend.pages.data_ingestion import DataIngestionPage

    app = QApplication.instance() or QApplication([])

    csv_file = tmp_path / "sales.csv"
    lines = ["id,item,price"] + [f"{i},Laptop_{i},{100 + i}" for i in range(1, 251)]
    csv_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (tmp_path / "raw_parquets").mkdir()

    monkeypatch.setattr(ext_mod, "get_extractors_root", lambda: tmp_path)

    orig_extract = ext_mod.CSVExtractor.extract

    def _slow_extract(self, progress_cb=None, cancel_event=None):
        time.sleep(0.25)
        self.chunk_size = 50
        return orig_extract(self, progress_cb=progress_cb, cancel_event=cancel_event)

    monkeypatch.setattr(ext_mod.CSVExtractor, "extract", _slow_extract)

    pg = DataIngestionPage()
    pg.input_file_path.setText(str(csv_file))
    ingested: list[dict] = []
    pct_seen: list[str] = []
    pg.ingest_requested.connect(ingested.append)

    pg.btn_process_data.click()
    pg.btn_show_data.click()

    deadline = time.time() + 10.0
    while time.time() < deadline:
        app.processEvents()
        txt = pg.loading_banner.lbl_pct.text()
        if txt.endswith("%"):
            pct_seen.append(txt)
        if ingested and pg.preview_model.total_row_count == 250 and not pg._retired_workers:
            break
        time.sleep(0.02)

    assert len(ingested) == 1
    assert ingested[0]["parquet_path"] and Path(ingested[0]["parquet_path"]).exists()
    assert pg.preview_model.total_row_count == 250
    assert pct_seen, "Expected % progress updates on LoadingBanner"
    assert not pg.loading_banner.isVisible()

    ingested.clear()
    pg.btn_show_data.click()
    pg.btn_process_data.click()

    deadline = time.time() + 10.0
    while time.time() < deadline:
        app.processEvents()
        if ingested and pg.preview_model.total_row_count == 250 and not pg._retired_workers:
            break
        time.sleep(0.02)

    assert len(ingested) == 1
    assert pg.preview_model.total_row_count == 250
    pg._cancel_background_workers()
    pg.close()
