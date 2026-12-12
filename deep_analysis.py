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

# Exact headers only: never guess column positions, merge cells or a person's identity.
TABLE_HEADERS = ("受檢者","檢查日期","檢驗項目","數值","單位")
METRIC_LABELS = {
    "收縮壓":"systolic_bp","舒張壓":"diastolic_bp","脈搏":"pulse",
    "SGPT/ALT":"alt","空腹血糖":"fasting_glucose","平均葡萄糖":"average_glucose",
    "HbA1c":"hba1c","總膽固醇":"total_cholesterol","三酸甘油脂":"triglycerides",
    "HDL":"hdl","LDL":"ldl",
}

def from_ocr_table(text, photo_id, member_aliases):
    """Parse explicit long or row-oriented wide Markdown tables; reject ambiguity.

    Alias mapping is trusted configuration, not supplied by the OCR model.
    No raw OCR or patient name is returned. Merged or unknown layouts require review.
    """
    if not isinstance(text,str) or len(text)>200000 or not isinstance(member_aliases,dict) or not member_aliases:
        raise ValueError("invalid table input")
    if any(not isinstance(k,str) or not k or not isinstance(v,str) or not v for k,v in member_aliases.items()):
        raise ValueError("invalid member mapping")
    grouped={}; active=False; found=False; count=0; wide=None
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            active=False; wide=None
            continue
        stripped=line.strip()
        if not stripped.endswith("|"): raise ValueError("incomplete table row")
        cells=tuple(c.strip() for c in stripped[1:-1].split("|"))
        if cells==TABLE_HEADERS:
            active=True; found=True; wide=None; continue
        if cells[:2]==("受檢者","檢查日期") and len(cells)>2:
            columns=[]
            for header in cells[2:]:
                match=re.fullmatch(r"(.+?)\s*[（(]([^()（）]+)[）)]",header)
                if not match or match.group(1).strip() not in METRIC_LABELS: raise ValueError("unknown column")
                metric=METRIC_LABELS[match.group(1).strip()]
                if match.group(2)!=UNITS[metric]: raise ValueError("unit mismatch")
                columns.append(metric)
            if len(set(columns))!=len(columns): raise ValueError("duplicate column")
            wide=columns; active=True; found=True; continue
        if not active:
            # Any other table makes the document ambiguous for this strict pilot.
            raise ValueError("unsupported table layout")
        if len(cells)==(len(wide)+2 if wide is not None else 5) and all(re.fullmatch(r":?-{3,}:?",c) for c in cells):
            continue
        if wide is not None:
            if len(cells)!=len(wide)+2 or cells[0] not in member_aliases: raise ValueError("ambiguous wide row")
            key=(member_aliases[cells[0]],cells[1])
            for metric,value in zip(wide,cells[2:]):
                if value in ("","-","—"): continue
                grouped.setdefault(key,[]).append(dict(metric=metric,value=value,unit=UNITS[metric]))
                count+=1
                if count>1100: raise ValueError("table too large")
            continue
        if len(cells)!=5:
            raise ValueError("ambiguous columns")
        name,day,label,value,unit=cells
        if name not in member_aliases or label not in METRIC_LABELS:
            raise ValueError("unresolved member or metric")
        member=member_aliases[name]
        key=(member,day)
        grouped.setdefault(key,[]).append(dict(metric=METRIC_LABELS[label],value=value,unit=unit))
        count+=1
        if count>1100: raise ValueError("table too large")
    if not found or not grouped: raise ValueError("no supported table")
    return normalize_result({"records":[dict(member_id=m,exam_date=d,measurements=ms) for (m,d),ms in grouped.items()]},photo_id,set(member_aliases.values()))
