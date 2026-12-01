from decimal import Decimal, InvalidOperation

from backend.app.patent_types import ActivityBand, ActivityProfile


def measurement_interval(measured: dict) -> ActivityBand | None:
    qualifier = measured.get("qualifier")
    if qualifier not in {"=", "<", "<=", ">", ">=", "RANGE"}:
        return None
    try:
        value = Decimal(measured["normalized_value"])
        upper = Decimal(measured["normalized_upper"]) if qualifier == "RANGE" else value
    except (InvalidOperation, TypeError, ValueError, KeyError):
        return None
    if not value.is_finite() or not upper.is_finite() or upper < value:
        return None
    return ActivityBand(
        label="measurement",
        lower=None if qualifier in {"<", "<="} else value,
        upper=None if qualifier in {">", ">="} else upper,
        lower_inclusive=qualifier in {"=", ">=", "RANGE"},
        upper_inclusive=qualifier in {"=", "<=", "RANGE"},
    )


def classify(observation: dict, profiles: dict[tuple[str, str, str], ActivityProfile]) -> dict:
    assay = observation["assay"]
    measured = observation.get("measurement") or {}
    interval = measurement_interval(measured)
    if interval is None:
        return {"status": "NO_NUMERIC_RESULT", "label": None}
    key = (str(assay.get("assay_id")), assay.get("endpoint"), measured.get("normalized_unit"))
    if assay.get("assay_id") is None or (profile := profiles.get(key)) is None:
        return {"status": "NO_PROFILE", "label": None}
    band = next((band for band in profile.bands if band.contains(interval)), None)
    if band is None:
        return {"status": "INDETERMINATE", "label": None}
    return {"status": "ASSIGNED", "label": band.label}
