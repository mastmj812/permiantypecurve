"""Blue Ox v2 endpoints: Land package on the deal, unit review, .gpkg export.

DB-free: the session is a MagicMock and the warehouse / assembly calls
are patched; the Land package is a GeoPackage built with sqlite3.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import shapely
from fastapi.testclient import TestClient

from app.api.auth import get_current_user
from app.db.models import Deal, DealLandPackage
from app.db.session import get_session
from app.exports.blueox import BlueOxContractError
from app.exports.blueox_gpkg import PdpBlock
from app.exports.blueox_gpkg_context import land_package_summary
from app.main import app
from app.pdp.export import PdpExportError
from tests.test_blueox_gpkg import _fixture, _pdp_well
from tests.test_blueox_gpkg_context import UNIT_A, UNIT_B, _gp

_DEAL_ID = uuid.uuid4()
_TC = str(uuid.uuid4())
_CONFIG: dict[str, Any] = {
    "codename": "summit",
    "curve_months": 360,
    "levels": [],
    "prepared_by": "mm",
    "zones": [
        {
            "type_curve_id": _TC,
            "zone_name": "WCA_1_N",
            "reserve_category": "PUD",
            "benches": ["WCA_1", "WCA_1_b"],
        },
        {
            "type_curve_id": _TC,
            "zone_name": "WCA",
            "reserve_category": "PUD",
            "benches": ["WCA_1", "WCA_2"],
        },
    ],
    "narvi_selections": [
        {"deal_id": "summit", "scenario_id": "plan_10363"},
        {"deal_id": "summit", "scenario_id": "plan_58226", "unit_id": "U-0000058226"},
        {"deal_id": "summit", "scenario_id": "plan_drawn"},
    ],
    "exclude_benches": [],
}


def _land_blob(tmp_path: Path) -> bytes:
    path = tmp_path / "Summit_land.gpkg"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE units (unit_id TEXT, unit_label TEXT, basin TEXT, geom BLOB)")
    conn.executemany(
        "INSERT INTO units VALUES (?, ?, ?, ?)",
        [
            ("U-0000010363", "10363_devon", "delaware", _gp(UNIT_A)),
            ("U-0000058226", "58226", "midland", _gp(UNIT_B)),
        ],
    )
    conn.execute("CREATE TABLE package_meta (key TEXT, value TEXT)")
    conn.executemany(
        "INSERT INTO package_meta VALUES (?, ?)",
        [("deal_codename", "Summit"), ("as_of_date", "2026-12-03"), ("schema_version", "2.0.0")],
    )
    conn.execute("CREATE TABLE well_interests (api10 TEXT, wi REAL)")
    conn.executemany("INSERT INTO well_interests VALUES (?, ?)", [("3002541359", 0.1)] * 2)
    conn.commit()
    conn.close()
    return path.read_bytes()


def _pkg(blob: bytes) -> SimpleNamespace:
    return SimpleNamespace(
        deal_id=_DEAL_ID,
        filename="Summit_land.gpkg",
        sha256="ab" * 32,
        content=blob,
        summary=land_package_summary(blob),
        uploaded_at=datetime(2026, 12, 5, 21, 0, tzinfo=UTC),
        uploaded_by="m@x.com",
    )


class _Store:
    """session.get() over a Deal and an optional Land package."""

    def __init__(self, config: dict[str, Any] | None = None, pkg: Any = None) -> None:
        self.deal = SimpleNamespace(
            id=_DEAL_ID, name="Summit", blueox_config=config, pdp_config=None
        )
        self.pkg = pkg
        self.session = MagicMock()
        self.session.get.side_effect = self._get
        self.session.execute.return_value.all.return_value = []  # no PDP forecasts
        self.session.add.side_effect = lambda row: setattr(self, "pkg", row)
        self.session.delete.side_effect = lambda _row: setattr(self, "pkg", None)

    def _get(self, model: Any, _key: Any) -> Any:
        if model is Deal:
            return self.deal
        if model is DealLandPackage:
            return self.pkg
        return SimpleNamespace(name="summit_wca_1_n", deal_id=_DEAL_ID)  # TypeCurve


@pytest.fixture
def store() -> _Store:
    return _Store()


@pytest.fixture
def client(store: _Store) -> Iterator[TestClient]:
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(email="m@x.com")
    app.dependency_overrides[get_session] = lambda: store.session
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_session, None)


_URL = f"/api/deals/{_DEAL_ID}"


def test_land_package_is_stored_replaced_and_removed(
    client: TestClient, store: _Store, tmp_path: Path
) -> None:
    assert client.get(f"{_URL}/land-package").json()["present"] is False
    blob = _land_blob(tmp_path)
    r = client.put(f"{_URL}/land-package", files={"file": ("Summit_land.gpkg", blob)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["present"] is True and body["filename"] == "Summit_land.gpkg"
    assert body["n_units"] == 2 and body["units_by_basin"] == {"delaware": 1, "midland": 1}
    assert (body["deal_codename"], body["as_of_date"]) == ("Summit", "2026-12-03")
    assert body["n_well_interest_wells"] == 1 and body["uploaded_by"] == "m@x.com"
    assert store.pkg.content == blob and len(store.pkg.sha256) == 64
    first = store.pkg
    client.put(f"{_URL}/land-package", files={"file": ("again.gpkg", blob)})
    assert store.pkg is first and first.filename == "again.gpkg"  # one row per deal
    assert client.delete(f"{_URL}/land-package").status_code == 204
    assert store.pkg is None


def test_a_file_without_a_units_layer_is_never_stored(
    client: TestClient, store: _Store, tmp_path: Path
) -> None:
    path = tmp_path / "portal.gpkg"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE DSU (DSU_Num TEXT, geom BLOB)")
    conn.commit()
    conn.close()
    r = client.put(f"{_URL}/land-package", files={"file": ("portal.gpkg", path.read_bytes())})
    assert r.status_code == 422 and "no usable `units` layer" in r.json()["detail"]
    r = client.put(f"{_URL}/land-package", files={"file": ("empty.gpkg", b"")})
    assert r.status_code == 422
    assert store.pkg is None and not store.session.commit.called


def test_unit_review_names_each_scenarios_land_unit(
    client: TestClient, store: _Store, tmp_path: Path
) -> None:
    store.deal.blueox_config = _CONFIG
    body = client.get(f"{_URL}/blueox-units").json()
    assert body["land_package"]["present"] is False and body["ready"] is False
    assert body["pdp"] == {
        "n_wells": 0,
        "n_streams": 0,
        "n_locked": 0,
        "data_through": None,
        "vdr_id": None,
        "n_monthly_wells": 0,
        "n_monthly_skipped": 0,
        "monthly_data_through": None,
        "n_monthly_signed": 0,
        "n_monthly_manual": 0,
        "n_monthly_excluded": 0,
        "n_ducs": 0,
        "n_ducs_assigned": 0,
    }
    assert body["units"] == []
    # zone benches resolve from config alone, Land file or not
    assert [(z["zone_name"], z["bench"]) for z in body["zones"]] == [
        ("WCA_1_N", "WCA_1"),
        ("WCA", None),
    ]
    assert "spans benches WCA_1, WCA_2" in body["zones"][1]["problem"]

    store.pkg = _pkg(_land_blob(tmp_path))
    aois = {
        "summit/plan_10363": shapely.to_wkb(UNIT_A),
        "summit/plan_drawn": shapely.to_wkb(shapely.box(-103.54, 32.52, -103.5267, 32.55)),
    }
    with (
        patch("app.api.deals.fetch_narvi_scenario_aois", return_value=aois),
        patch("app.api.deals.get_warehouse_session", return_value=iter([MagicMock()])),
    ):
        body = client.get(f"{_URL}/blueox-units").json()
    a, b, c = body["units"]
    assert (a["unit_id"], a["basin"], a["stated"]) == ("U-0000010363", "delaware", False)
    assert a["overlap"] == pytest.approx(1.0) and a["problem"] is None
    # stated on the scenario; it has no outline in narvi at all
    assert (b["unit_id"], b["basin"], b["stated"], b["overlap"]) == (
        "U-0000058226",
        "midland",
        True,
        None,
    )
    assert c["unit_id"] is None and "state its unit_id" in c["problem"]
    assert c["candidates"][0]["unit_id"] == "U-0000010363"
    assert c["candidates"][0]["overlap"] == pytest.approx(0.665, abs=0.01)
    assert body["ready"] is False


def test_gpkg_export_needs_a_config_and_a_land_package(client: TestClient, store: _Store) -> None:
    r = client.post(f"{_URL}/blueox-export.gpkg")
    assert r.status_code == 400 and "no saved blue ox config" in r.json()["detail"]
    store.deal.blueox_config = _CONFIG
    with patch("app.api.deals._scenario_status", return_value=[]):
        r = client.post(f"{_URL}/blueox-export.gpkg")
    assert r.status_code == 400 and "store Land's <Deal>_land.gpkg" in r.json()["detail"]


def test_gpkg_export_is_named_for_lands_codename_and_not_logged(
    client: TestClient, store: _Store, tmp_path: Path
) -> None:
    store.deal.blueox_config = _CONFIG
    store.pkg = _pkg(_land_blob(tmp_path))
    data, ctx = _fixture()
    seen: dict[str, Any] = {}

    def _ctx(_session: Any, _req: Any, d: Any, units: Any) -> Any:
        seen["data"], seen["units"] = d, units
        return ctx

    with (
        patch("app.api.deals._scenario_status", return_value=[]),
        patch("app.api.deals._collect_blueox_data", return_value=data),
        patch("app.api.deals._collect_gpkg_context", side_effect=_ctx),
    ):
        r = client.post(f"{_URL}/blueox-export.gpkg")
    assert r.status_code == 200, r.text
    assert r.headers["content-disposition"] == 'attachment; filename="Summit_eng.gpkg"'
    assert r.content[:16] == b"SQLite format 3\x00"
    assert seen["data"].codename == "Summit" and "Summit_eng.gpkg" in seen["data"].governing_export
    assert [u.unit_id for u in seen["units"]] == ["U-0000010363", "U-0000058226"]
    assert not store.session.add.called  # the export log stays the workbook's

    stale = [{"deal_id": "summit", "scenario_id": "plan_10363", "stale": True}]
    with patch("app.api.deals._scenario_status", return_value=stale):
        r = client.post(f"{_URL}/blueox-export.gpkg")
    assert r.status_code == 409

    with (
        patch("app.api.deals._scenario_status", return_value=[]),
        patch("app.api.deals._collect_blueox_data", return_value=data),
        patch(
            "app.api.deals._collect_gpkg_context",
            side_effect=BlueOxContractError("summit/plan_drawn: no Land unit matches"),
        ),
    ):
        r = client.post(f"{_URL}/blueox-export.gpkg")
    assert r.status_code == 422 and "no Land unit matches" in r.json()["detail"]


def test_pdp_forecasts_ride_only_when_asked(
    client: TestClient, store: _Store, tmp_path: Path
) -> None:
    store.deal.blueox_config = _CONFIG
    store.deal.pdp_config = {"vdr_id": "alchemist_vdr"}
    store.pkg = _pkg(_land_blob(tmp_path))
    data, ctx = _fixture()
    block = PdpBlock(
        wells=(_pdp_well("4230112345"),),
        manifest=(("pdp_forecast_wells", "1"),),
    )
    seen: dict[str, Any] = {}

    def _assemble(_s: Any, _deal: Any, in_drop: Any, **_kw: Any) -> PdpBlock:
        seen["in_drop"] = in_drop
        return block

    def _post(qs: str = "") -> Any:
        with (
            patch("app.api.deals._scenario_status", return_value=[]),
            patch("app.api.deals._collect_blueox_data", return_value=data),
            patch("app.api.deals._collect_gpkg_context", return_value=ctx),
            patch("app.api.deals.pdp_gpkg.assemble_block", side_effect=_assemble),
        ):
            return client.post(f"{_URL}/blueox-export.gpkg{qs}")

    def _count(content: bytes) -> int:
        path = tmp_path / "out.gpkg"
        path.write_bytes(content)
        conn = sqlite3.connect(path)
        try:
            return int(conn.execute("SELECT count(*) FROM pdp_forecast_catalog").fetchone()[0])
        finally:
            conn.close()

    r = _post()
    assert r.status_code == 200 and _count(r.content) == 0 and not seen
    r = _post("?include_pdp=true")
    assert r.status_code == 200, r.text
    assert _count(r.content) == 1
    # the drop's own context producers hand their Land unit to the PDP rows
    assert seen["in_drop"]["3002541359"][0] == "U-0000010363"

    with (
        patch("app.api.deals._scenario_status", return_value=[]),
        patch("app.api.deals._collect_blueox_data", return_value=data),
        patch("app.api.deals._collect_gpkg_context", return_value=ctx),
        patch(
            "app.api.deals.pdp_gpkg.assemble_block",
            side_effect=PdpExportError("no PDP forecasts for this deal"),
        ),
    ):
        r = client.post(f"{_URL}/blueox-export.gpkg?include_pdp=true")
    assert r.status_code == 422 and "no PDP forecasts" in r.json()["detail"]
