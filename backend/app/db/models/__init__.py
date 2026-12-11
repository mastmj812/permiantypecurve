"""Importing this package ensures every mapped class is registered with
``Base.metadata`` — Alembic's env.py imports from here for autogenerate.
"""

from app.db.models.blueox_exports import BlueOxExport
from app.db.models.deal_land_packages import DealLandPackage
from app.db.models.deal_polygons import DealPolygon
from app.db.models.deals import Deal
from app.db.models.forecasts import FitMethod, Forecast, ModelType, Stream
from app.db.models.novi_forecast_monthly import NoviForecastMonthly
from app.db.models.pdp import PdpForecast, VdrDailyProduction
from app.db.models.pdp_monthly import PdpMonthlyForecast
from app.db.models.production_monthly import ProductionMonthly
from app.db.models.sync_state import SyncEntity, SyncJob, SyncJobStatus, SyncWatermark
from app.db.models.tag_review import TagReviewItem
from app.db.models.type_curves import AlignmentMethod, NormalizationBasis, TypeCurve
from app.db.models.users import User
from app.db.models.wells import Well, WellStatus

__all__ = [
    "AlignmentMethod",
    "BlueOxExport",
    "Deal",
    "DealLandPackage",
    "DealPolygon",
    "FitMethod",
    "Forecast",
    "ModelType",
    "NormalizationBasis",
    "NoviForecastMonthly",
    "PdpForecast",
    "PdpMonthlyForecast",
    "ProductionMonthly",
    "Stream",
    "SyncEntity",
    "SyncJob",
    "SyncJobStatus",
    "SyncWatermark",
    "TagReviewItem",
    "TypeCurve",
    "User",
    "VdrDailyProduction",
    "Well",
    "WellStatus",
]
