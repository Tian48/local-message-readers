"""Tests for the channel-agnostic refresh & throttle module (readers/refresh.py)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from readers.archive import Archive
from readers.refresh import RefreshOutcome, run_refresh

TZ = timezone(timedelta(hours=8))


def test_clean_refresh_of_one_channel_never_throttles_another_channel(
    tmp_path: Path, use_settings
) -> None:
    """Refreshing channel alpha with a profile key must never satisfy channel beta's throttle."""
    use_settings(refresh_min_interval_seconds=120)
    arc = Archive(db_path=tmp_path / "arc.db")
    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)

    alpha_refresh = MagicMock(return_value=RefreshOutcome(success=True))
    out_alpha1, failures_alpha1 = run_refresh(
        channel="alpha",
        profile_key="shared-profile",
        archive=arc,
        refresh_fn=alpha_refresh,
        now=lambda: t0,
    )
    assert out_alpha1["status"] == "ok"
    assert failures_alpha1 == []
    assert alpha_refresh.call_count == 1
    assert arc.get_clean_refresh("alpha") == (t0.timestamp(), "shared-profile")
    assert arc.get_clean_refresh("beta") is None

    # Channel beta uses the exact same profile_key within the interval, yet must still refresh
    t1 = t0 + timedelta(seconds=10)
    beta_refresh = MagicMock(return_value=RefreshOutcome(success=True))
    out_beta, failures_beta = run_refresh(
        channel="beta",
        profile_key="shared-profile",
        archive=arc,
        refresh_fn=beta_refresh,
        now=lambda: t1,
    )
    assert out_beta["status"] == "ok"
    assert failures_beta == []
    assert beta_refresh.call_count == 1
    assert arc.get_clean_refresh("beta") == (t1.timestamp(), "shared-profile")

    # Channel alpha is still throttled within its interval
    t2 = t0 + timedelta(seconds=20)
    alpha_refresh_2 = MagicMock(side_effect=AssertionError("alpha should be throttled"))
    out_alpha2, _ = run_refresh(
        channel="alpha",
        profile_key="shared-profile",
        archive=arc,
        refresh_fn=alpha_refresh_2,
        now=lambda: t2,
    )
    assert out_alpha2["status"] == "skipped"
    assert "within 120s interval" in out_alpha2["reason"]


def test_pessimistic_token_cleared_on_exception_failures_and_error(
    tmp_path: Path, use_settings
) -> None:
    """Rule A2: token is dropped before refresh and restored only on success with zero failures."""
    use_settings(refresh_min_interval_seconds=120)
    arc = Archive(db_path=tmp_path / "arc.db")
    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)

    # 1. Exception mid-refresh clears any prior token
    arc.set_clean_refresh("alpha", t0.timestamp(), "prof-1")
    with pytest.raises(RuntimeError, match="boom"):
        run_refresh(
            channel="alpha",
            profile_key="prof-1",
            archive=arc,
            refresh_fn=MagicMock(side_effect=RuntimeError("boom")),
            force_refresh=True,
            now=lambda: t0 + timedelta(seconds=5),
        )
    assert arc.get_clean_refresh("alpha") is None

    # 2. Success with per-item failures leaves no token
    arc.set_clean_refresh("alpha", t0.timestamp(), "prof-1")
    out_partial, failures_partial = run_refresh(
        channel="alpha",
        profile_key="prof-1",
        archive=arc,
        refresh_fn=MagicMock(return_value=RefreshOutcome(success=True, failures=["bad item"])),
        force_refresh=True,
        now=lambda: t0 + timedelta(seconds=10),
    )
    assert out_partial["status"] == "ok"
    assert failures_partial == ["bad item"]
    assert arc.get_clean_refresh("alpha") is None

    # 3. Failed outcome leaves no token and reports error
    arc.set_clean_refresh("alpha", t0.timestamp(), "prof-1")
    out_fail, failures_fail = run_refresh(
        channel="alpha",
        profile_key="prof-1",
        archive=arc,
        refresh_fn=MagicMock(
            return_value=RefreshOutcome(success=False, failures=["broken"], error="source down")
        ),
        force_refresh=True,
        now=lambda: t0 + timedelta(seconds=15),
    )
    assert out_fail["status"] == "failed"
    assert out_fail["error"] == "source down"
    assert failures_fail == ["broken"]
    assert arc.get_clean_refresh("alpha") is None


def test_no_refresh_preserves_existing_token_and_reports_reason(
    tmp_path: Path, use_settings
) -> None:
    use_settings(refresh_min_interval_seconds=120)
    arc = Archive(db_path=tmp_path / "arc.db")
    t0 = datetime(2026, 11, 20, 9, 0, 0, tzinfo=TZ)
    arc.set_clean_refresh("alpha", t0.timestamp(), "prof-1")

    refresh_fn = MagicMock(side_effect=AssertionError("should not run"))
    outcome, failures = run_refresh(
        channel="alpha",
        profile_key="prof-1",
        archive=arc,
        refresh_fn=refresh_fn,
        no_refresh=True,
        now=lambda: t0 + timedelta(seconds=5),
    )
    assert outcome["status"] == "skipped"
    assert "--no-refresh" in outcome["reason"]
    assert failures == []
    assert arc.get_clean_refresh("alpha") == (t0.timestamp(), "prof-1")


def test_refresh_and_no_refresh_together_raises(tmp_path: Path) -> None:
    arc = Archive(db_path=tmp_path / "arc.db")
    with pytest.raises(ValueError, match="--refresh and --no-refresh"):
        run_refresh(
            channel="alpha",
            profile_key="prof-1",
            archive=arc,
            refresh_fn=lambda: RefreshOutcome(success=True),
            force_refresh=True,
            no_refresh=True,
        )


def test_current_up_to_and_channel_label(tmp_path: Path) -> None:
    arc = Archive(db_path=tmp_path / "arc.db")

    # Never synced: includes current_up_to_reason using channel_label (or channel)
    out1, _ = run_refresh(
        channel="beta",
        profile_key="prof-1",
        archive=arc,
        refresh_fn=lambda: RefreshOutcome(success=True),
        channel_label="BetaApp",
    )
    assert out1["current_up_to"] is None
    assert "BetaApp" in out1["current_up_to_reason"]

    # After a successful cache sync: current_up_to is populated and reason is omitted
    arc.record_sync("beta", source="cache", status="ok", sync_time="2026-11-20T09:00:00+08:00")
    out2, _ = run_refresh(
        channel="beta",
        profile_key="prof-1",
        archive=arc,
        refresh_fn=lambda: RefreshOutcome(success=True),
        force_refresh=True,
        channel_label="BetaApp",
    )
    assert out2["current_up_to"] == "2026-11-20T09:00:00+08:00"
    assert "current_up_to_reason" not in out2
