"""Tests for configurable-frequency Auto Ingestion on DataIngestionPage."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def test_auto_ingestion_interval_and_validation(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from frontend.pages.data_ingestion import DataIngestionPage

    QApplication.instance() or QApplication([])
    page = DataIngestionPage()

    page.spin_auto_interval.setValue(30)
    page.combo_auto_unit.setCurrentIndex(0)  # Seconds
    assert page.auto_interval_ms() == 30_000

    page.spin_auto_interval.setValue(2)
    page.combo_auto_unit.setCurrentIndex(1)  # Minutes
    assert page.auto_interval_ms() == 120_000

    page.spin_auto_interval.setValue(1)
    page.combo_auto_unit.setCurrentIndex(2)  # Hours
    assert page.auto_interval_ms() == 3_600_000

    # Without a file path selected, starting auto-ingest refuses cleanly
    page.input_file_path.clear()
    page.var_file_path = ""
    assert page.start_auto_ingestion() is False
    assert page._auto_ingest_active is False
    assert not page._auto_ingest_timer.isActive()

    page._cancel_background_workers()
    page.close()


def test_auto_ingestion_runs_on_schedule_and_stops(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from frontend.pages.data_ingestion import DataIngestionPage

    csv_file = tmp_path / "stream.csv"
    csv_file.write_text("id,val\n1,10\n", encoding="utf-8")

    app = QApplication.instance() or QApplication([])
    page = DataIngestionPage()
    page.input_file_path.setText(str(csv_file))
    page.var_file_path = str(csv_file)
    page.combo_auto_source.setCurrentIndex(1)  # CSV / Excel File
    page.spin_auto_interval.setValue(1)
    page.combo_auto_unit.setCurrentIndex(0)  # 1 second
    page.chk_auto_run_now.setChecked(True)

    emitted: list[dict] = []
    page.ingest_requested.connect(emitted.append)

    call_count = 0

    def _fake_extract(cls_name, progress_cb=None, cancel_event=None):
        nonlocal call_count
        call_count += 1
        return str(tmp_path / f"raw_{call_count}.parquet")

    with patch.object(page, "_execute_extractor", side_effect=_fake_extract):
        assert page.start_auto_ingestion() is True
        assert page._auto_ingest_active is True
        assert page._auto_ingest_timer.isActive()

        # Wait for immediate run to complete
        deadline = time.monotonic() + 5.0
        while len(emitted) < 1 and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)

        assert len(emitted) == 1
        assert page._auto_run_count == 1

        # Trigger scheduled tick and wait for second run
        page._on_auto_ingest_tick()
        deadline = time.monotonic() + 5.0
        while len(emitted) < 2 and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)

        assert len(emitted) == 2
        assert page._auto_run_count == 2
        assert "raw_2.parquet" in page.lbl_auto_status.text()

    page.stop_auto_ingestion()
    assert page._auto_ingest_active is False
    assert not page._auto_ingest_timer.isActive()
    assert page.combo_auto_source.isEnabled()

    page._cancel_background_workers()
    page.close()


def test_auto_ingestion_skips_overlapping_run(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from frontend.pages.data_ingestion import DataIngestionPage

    QApplication.instance() or QApplication([])
    page = DataIngestionPage()

    class _RunningDummy:
        def isRunning(self):
            return True

    page._auto_ingest_active = True
    page._auto_ingest_source_key = "file"
    page._process_workers["file"] = _RunningDummy()  # type: ignore[assignment]

    with patch.object(page, "_on_process_data_clicked") as mock_proc:
        page._on_auto_ingest_tick()
        mock_proc.assert_not_called()

    assert "still in progress" in page.lbl_auto_status.text()
    page._process_workers["file"] = None
    page._cancel_background_workers()
    page.close()
