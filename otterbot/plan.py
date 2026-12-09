"""
The extraction plan: how to turn a paper's tables into OTTER photometry.

The extraction agent (or the heuristic planner, without a model) only decides
*how* to read each table and answers questions about the text. Values are then
copied out of the tables by code (build.py), so every number is either "direct"
(copied) or "derived" (computed by a stated method), never typed by the model.

PLAN_SCHEMA is the JSON schema the model's output is constrained to.
"""

from __future__ import annotations

FLAG_KEYS = ("corr_k", "corr_s", "corr_av", "corr_host", "corr_hostav")

_EVIDENCE = {
    "type": "object",
    "properties": {
        "quote": {
            "type": ["string", "null"],
            "description": "verbatim sentence from the paper supporting this",
        },
        "location": {
            "type": ["string", "null"],
            "description": "the 'file:line' prefix of the quoted line",
        },
    },
    "required": ["quote", "location"],
    "additionalProperties": False,
}

_FLAG = {
    "type": "object",
    "properties": {
        "value": {
            "type": ["boolean", "null"],
            "description": "true/false if the paper says so, null if not stated",
        },
        "evidence": _EVIDENCE,
    },
    "required": ["value", "evidence"],
    "additionalProperties": False,
}

_COLREF = {
    "type": ["integer", "null"],
    "description": "0-based column index in the table, or null",
}

_MEASUREMENT = {
    "type": "object",
    "properties": {
        "value_column": {"type": "integer"},
        "date_column": {
            "type": ["integer", "null"],
            "description": "this column's own date column, when the table pairs "
            "each value column with a date column; null to use the table's",
        },
        "error_column": _COLREF,
        "filter": {
            "type": ["string", "null"],
            "description": "band name if fixed for this column (e.g. 'g', 'UVW1')",
        },
        "filter_column": _COLREF,
        "frequency_ghz": {"type": ["number", "null"]},
        "frequency_column": _COLREF,
        "energy_band_kev": {
            "type": ["array", "null"],
            "items": {"type": "number"},
            "description": "[min, max] for X-ray",
        },
        "unit": {
            "type": "string",
            "description": "astropy-parsable unit of the values, or 'mag'",
        },
        "unit_scale": {
            "type": ["number", "null"],
            "description": "multiply values by this (e.g. 1e-14 when the header "
            "says 'Flux (10^-14 erg/s/cm^2)'), or null",
        },
        "mag_system": {
            "type": "string",
            "enum": ["AB", "Vega"],
            "description": "magnitude system; flux columns give AB, which is ignored",
        },
        "mag_system_basis": {
            "anyOf": [
                {"type": "string", "enum": ["text", "table", "assumed"]},
                {"type": "null"},
            ],
            "description": "text: the paper says so (quote it); table: the table's "
            "header, units or notes say so; assumed: chosen from the filter and "
            "telescope. null for fluxes",
        },
        "mag_system_evidence": _EVIDENCE,
        "mag_system_reason": {
            "type": ["string", "null"],
            "description": "for 'table', the header or note that says so; for "
            "'assumed', why this system fits the filter and telescope",
        },
        "obs_type": {"type": "string", "enum": ["uvoir", "radio", "xray"]},
        "all_upper_limits": {
            "type": "boolean",
            "description": "true when every value in the column is an upper limit "
            "although its cells carry no '<' (e.g. a table of 3-sigma limits)",
        },
    },
    "required": [
        "value_column",
        "date_column",
        "error_column",
        "filter",
        "filter_column",
        "frequency_ghz",
        "frequency_column",
        "energy_band_kev",
        "unit",
        "unit_scale",
        "mag_system",
        "mag_system_basis",
        "mag_system_evidence",
        "mag_system_reason",
        "obs_type",
        "all_upper_limits",
    ],
    "additionalProperties": False,
}

_TABLE = {
    "type": "object",
    "properties": {
        "table_id": {"type": "string"},
        "use": {
            "type": "boolean",
            "description": "true only for tables of photometry this paper presents",
        },
        "reason": {"type": "string"},
        "object_name": {
            "type": ["string", "null"],
            "description": "the object, if the whole table is one object",
        },
        "object_column": _COLREF,
        "objects_from_group_rows": {
            "type": "boolean",
            "description": "true if full-width rows label the object of the rows below",
        },
        "date_column": {"type": "integer"},
        "date_format": {
            "type": "string",
            "enum": [
                "mjd",
                "jd",
                "mjd_offset",
                "jd_offset",
                "iso",
                "ymd_text",
                "phase",
                "decimal_year",
            ],
        },
        "date_offset_mjd": {
            "type": ["number", "null"],
            "description": "MJD to add for *_offset and phase formats",
        },
        "date_offset_evidence": _EVIDENCE,
        "phase_reference": {
            "type": "string",
            "enum": ["offset", "column", "discovery"],
            "description": "for phase dates, where the reference epoch comes from: "
            "offset = date_offset_mjd; column = date_reference_column (one "
            "reference date per row); discovery = each object's discovery_date",
        },
        "date_reference_column": _COLREF,
        "measurements": {"type": "array", "items": _MEASUREMENT},
        "telescope": {"type": ["string", "null"]},
        "telescope_column": _COLREF,
        "instrument": {"type": ["string", "null"]},
        "instrument_column": _COLREF,
        "reference_column": {
            "type": ["integer", "null"],
            "description": "column giving the source of each row, if rows mix new "
            "data with literature data",
        },
        "upper_limit_sigma": {"type": ["number", "null"]},
        "flags": {
            "type": "object",
            "properties": {k: _FLAG for k in FLAG_KEYS},
            "required": list(FLAG_KEYS),
            "additionalProperties": False,
        },
    },
    "required": [
        "table_id",
        "use",
        "reason",
        "object_name",
        "object_column",
        "objects_from_group_rows",
        "date_column",
        "date_format",
        "date_offset_mjd",
        "date_offset_evidence",
        "phase_reference",
        "date_reference_column",
        "measurements",
        "telescope",
        "telescope_column",
        "instrument",
        "instrument_column",
        "reference_column",
        "upper_limit_sigma",
        "flags",
    ],
    "additionalProperties": False,
}

_OBJECT = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "aliases": {"type": "array", "items": {"type": "string"}},
        "ra": {
            "type": ["string", "null"],
            "description": "J2000 RA as hh:mm:ss.ss or decimal degrees, rewritten "
            "from the paper's form; the quote keeps the original",
        },
        "dec": {
            "type": ["string", "null"],
            "description": "J2000 Dec as +dd:mm:ss.s or decimal degrees",
        },
        "coord_evidence": _EVIDENCE,
        "redshift": {"type": ["number", "null"]},
        "redshift_evidence": _EVIDENCE,
        "classification": {
            "type": ["string", "null"],
            "description": "e.g. 'TDE', 'SN Ia', 'SN IIb', 'GRB'",
        },
        "classification_evidence": _EVIDENCE,
        "discovery_date": {
            "type": ["string", "null"],
            "description": "ISO date (YYYY-MM-DD) of discovery if stated",
        },
        "discovery_evidence": _EVIDENCE,
    },
    "required": [
        "name",
        "aliases",
        "ra",
        "dec",
        "coord_evidence",
        "redshift",
        "redshift_evidence",
        "classification",
        "classification_evidence",
        "discovery_date",
        "discovery_evidence",
    ],
    "additionalProperties": False,
}

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "objects": {"type": "array", "items": _OBJECT},
        "tables": {"type": "array", "items": _TABLE},
        "notes": {"type": "string"},
    },
    "required": ["objects", "tables", "notes"],
    "additionalProperties": False,
}

TRIAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "transient": {"type": "boolean"},
        "observational": {"type": "boolean"},
        "new_data": {"type": "boolean"},
        "photometry": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["transient", "observational", "new_data", "photometry", "reason"],
    "additionalProperties": False,
}


def empty_evidence() -> dict:
    return {"quote": None, "location": None}


def unknown_flags() -> dict:
    return {k: {"value": None, "evidence": empty_evidence()} for k in FLAG_KEYS}
