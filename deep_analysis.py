"""Versioned medical extraction contract; no network, persistence or authorization."""
from datetime import date
from decimal import Decimal, InvalidOperation
import re

SCHEMA = "health-check.v1"
UNITS = {
    "systolic_bp":"mmHg", "diastolic_bp":"mmHg", "pulse":"bpm",
    "alt":"U/L", "fasting_glucose":"mg/dL", "average_glucose":"mg/dL",
    "hba1c":"%", "total_cholesterol":"mg/dL", "triglycerides":"mg/dL",
    "hdl":"mg/dL", "ldl":"mg/dL",
}

def normalize_result(raw, photo_id, allowed_members):
    """Reject malformed data, never infer missing values or member identities.

    Member IDs are resolved by an authorized consumer, not model guesses.
    All extracted records remain unverified until independently reviewed.
    """
    if type(photo_id) is not int or photo_id <= 0:
        raise ValueError("invalid source")
    if not isinstance(raw,dict) or set(raw)!={"records"} or not isinstance(raw["records"],list) or len(raw["records"])>100:
        raise ValueError("invalid result")
    records=[]
    for row in raw["records"]:
        if not isinstance(row,dict) or set(row)!={"member_id","exam_date","measurements"}:
            raise ValueError("invalid record")
        member=row["member_id"]
        if member is not None and (not isinstance(member,str) or member not in allowed_members):
            raise ValueError("unknown member")
        day=row["exam_date"]
        if day is not None:
            if not isinstance(day,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",day):
                raise ValueError("invalid examination date")
            date.fromisoformat(day)
        measures=row["measurements"]
        if not isinstance(measures,list) or len(measures)>len(UNITS):
            raise ValueError("invalid measurements")
        seen=set(); normalized=[]
        for m in measures:
            if not isinstance(m,dict) or set(m)!={"metric","value","unit"}:
                raise ValueError("invalid measurement")
            metric=m["metric"]
            if not isinstance(metric,str) or metric not in UNITS or metric in seen:
                raise ValueError("unknown or repeated metric")
            seen.add(metric)
            value=m["value"]; unit=m["unit"]
            if not isinstance(value,str) or not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,6})?",value):
                raise ValueError("invalid numeric text")
            try:
                number=Decimal(value)
            except InvalidOperation as exc:
                raise ValueError("invalid number") from exc
            if not number.is_finite() or unit!=UNITS[metric]:
                raise ValueError("unit or value requires review")
            normalized.append(dict(metric=metric,value=value,unit=unit))
        records.append(dict(member_id=member,exam_date=day,measurements=normalized,
                            status="needs_review"))
    return dict(schema=SCHEMA,photo_id=photo_id,records=records)
