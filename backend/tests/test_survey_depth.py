"""Survey landing depth, planned flag and tag source: warehouse -> wells -> /details.

The Inspect gun-barrel plots the survey's lateral-median TVD and marks the
wells whose depth is not a measured landing. DB-free: SQL shape, the DTO,
the upsert mapping and the trust class.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from types import SimpleNamespace

from app.db.models.wells import Well
from app.ingest.wells import header_to_upsert_values
from app.warehouse_client.base import WellHeader
from app.warehouse_client.wells import _FETCH_ONE_SQL, _HEADER_COLUMNS_SQL, fetch_well_headers
from app.wells_api.detail import _LITE_COLUMNS, _row_to_lite, depth_basis


def test_both_fetch_paths_join_the_lateral_survey() -> None:
    single = str(_FETCH_ONE_SQL)
    bulk = inspect.getsource(fetch_well_headers)
    for sql in (single, bulk):
        assert "LEFT JOIN curated.well_lateral_survey wls ON wls.api10 = we.api10" in sql
    for block in (single, _HEADER_COLUMNS_SQL):
        assert "wls.lat_tvd_p50_ft" in block
        assert "we.formation_blueox_source" in block
        assert "we.directional_survey_is_planned" in block


def test_upsert_values_carry_survey_depth_planned_flag_and_tag_source() -> None:
    h = WellHeader(
        api10="4200000001",
        tvd_ft=11_270.0,
        lat_tvd_p50_ft=11_234.5,
        directional_survey_is_planned=False,
        formation_blueox_source="rule_step1",
    )
    v = header_to_upsert_values(h, datetime.now(UTC))
    assert v["tvd_ft"] == 11_270.0  # the header TVD is untouched
    assert v["lat_tvd_p50_ft"] == 11_234.5
    assert v["directional_survey_is_planned"] is False
    assert v["formation_blueox_source"] == "rule_step1"
    for col in ("lat_tvd_p50_ft", "directional_survey_is_planned", "formation_blueox_source"):
        assert col in Well.__table__.columns


def test_depth_basis_follows_the_warehouse_evidence_rule() -> None:
    assert depth_basis(11_270, 11_234.5, False) == "survey"
    assert depth_basis(11_270, None, None) == "header"
    assert depth_basis(11_300, None, False) == "header_round100"
    assert depth_basis(11_300, 11_288.0, False) == "survey"  # a survey rescues a round header
    assert depth_basis(11_270, 11_234.5, True) == "planned"  # a plan, whatever depth it carries
    assert depth_basis(None, 11_234.5, False) == "survey"
    assert depth_basis(None, None, True) is None


def test_lite_rows_expose_the_depth_fields() -> None:
    names = {getattr(c, "key", None) or getattr(c, "name", None) for c in _LITE_COLUMNS}
    assert {"lat_tvd_p50_ft", "directional_survey_is_planned", "formation_blueox_source"} <= names
    row = SimpleNamespace(**{n: None for n in names if n})
    row.api10, row.tvd_ft, row.lat_tvd_p50_ft = "4200000001", 11_300.0, None
    row.formation_blueox_source = "enverus"
    lite = _row_to_lite(row)
    assert lite.depth_basis == "header_round100"
    assert lite.lat_tvd_p50_ft is None and lite.formation_blueox_source == "enverus"
