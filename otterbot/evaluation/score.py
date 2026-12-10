"""
Score otterbot output against the frozen gold set.

Predictions are OTTER JSON documents laid out as <pred>/<case id>/*.json (one
document per object). Triage predictions are optional, in <pred>/triage.json as
{case id: {"transient": bool, "observational": bool, "new_data": bool,
"photometry": bool}}. Quote verification results are optional, per case, in
<pred>/<case id>/quote_checks.json as {"verified": int, "total": int}.

Gold may hold only part of a paper's data, so photometry recall against gold is
the primary number. Predicted rows with no gold counterpart are reported as
"extra" rather than as errors.

Usage: python -m otterbot.evaluation.score --pred <dir> [--gold eval/gold]
                                            [--cases eval/cases.yaml] [--json out]
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import warnings
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import astropy.units as u
import yaml
from astropy.coordinates import SkyCoord
from astropy.time import Time

CORR_KEYS = ("corr_k", "corr_s", "corr_av", "corr_host", "corr_hostav")
TRIAGE_KEYS = ("transient", "observational", "new_data", "photometry")


@dataclass
class Tolerances:
    object_sep_arcsec: float = 3.0
    date_match_days: float = 0.5
    date_exact_days: float = 0.01
    wave_rel: dict = field(
        default_factory=lambda: {"uvoir": 0.05, "radio": 0.05, "xray": 0.25}
    )
    mag_abs: float = 0.02
    flux_rel: float = 0.01
    err_rel: float = 0.1
    mag_err_abs: float = 0.01
    coord_arcsec: float = 1.0
    redshift_abs: float = 5e-4
    discovery_days: float = 1.0


# ---------------------------------------------------------------------------
# normalization helpers


def _as_list(v, n):
    """Broadcast a scalar-or-list dataset value to n rows"""
    if isinstance(v, list) and len(v) == n:
        return v
    return [v] * n


def _is_unknown(v) -> bool:
    return v is None or v == "null" or (isinstance(v, float) and math.isnan(v))


def _flag(v):
    """True/False, or None when unknown"""
    if _is_unknown(v):
        return None
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "1", "yes"):
            return True
        if s in ("false", "0", "no"):
            return False
        return None
    return bool(v)


_MAG_SYSTEMS = {
    "ab": "AB",
    "mag(ab)": "AB",
    "abmag": "AB",
    "vega": "Vega",
    "mag(vega)": "Vega",
    "vegamag": "Vega",
    "mag": None,
}


def unit_kind(unit) -> tuple[str, object]:
    """
    Classify a raw_units string. Returns (kind, detail):
      ("mag", "AB" | "Vega" | None), ("fnu", None), ("flux", None),
      ("other", unit string), or ("unknown", None)
    """
    if _is_unknown(unit):
        return ("unknown", None)
    s = str(unit).strip()
    if s.lower() in _MAG_SYSTEMS:
        return ("mag", _MAG_SYSTEMS[s.lower()])
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            un = u.Unit(s)
    except ValueError:
        return ("other", s)
    if un.is_equivalent(u.uJy):
        return ("fnu", None)
    if un.is_equivalent(u.erg / u.s / u.cm**2):
        return ("flux", None)
    return ("other", un.to_string())


def normalize_value(val, unit):
    """Convert a value to uJy (fnu) or erg/s/cm^2 (flux); magnitudes unchanged"""
    if _is_unknown(val):
        return None
    kind, _ = unit_kind(unit)
    try:
        val = float(val)
    except (TypeError, ValueError):
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if kind == "fnu":
            return (val * u.Unit(str(unit))).to(u.uJy).value
        if kind == "flux":
            return (val * u.Unit(str(unit))).to(u.erg / u.s / u.cm**2).value
    return val


def to_mjd(date, fmt) -> float | None:
    if _is_unknown(date):
        return None
    fmt = str(fmt).strip().lower() if not _is_unknown(fmt) else None
    try:
        if fmt in ("mjd", "jd"):
            return float(Time(float(date), format=fmt).mjd)
        return float(Time(str(date).strip()).mjd)
    except (ValueError, TypeError):
        return None


def filter_wavelengths(doc: dict) -> dict:
    """filter_key -> effective wavelength in nm, from filter_alias"""
    out = {}
    for f in doc.get("filter_alias") or []:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                if not _is_unknown(f.get("wave_eff")) and f.get("wave_units"):
                    q = float(f["wave_eff"]) * u.Unit(f["wave_units"])
                elif not _is_unknown(f.get("freq_eff")) and f.get("freq_units"):
                    q = float(f["freq_eff"]) * u.Unit(f["freq_units"])
                else:
                    continue
                out[f["filter_key"]] = q.to(u.nm, equivalencies=u.spectral()).value
        except (ValueError, TypeError):
            continue
    return out


def filter_bands_kev(doc: dict) -> dict:
    """filter_key -> (low, high) energy in keV, for filters with a wavelength range"""
    out = {}
    for f in doc.get("filter_alias") or []:
        try:
            unit = u.Unit(f["wave_units"])
            ends = [
                (float(f[k]) * unit).to(u.keV, equivalencies=u.spectral()).value
                for k in ("wave_min", "wave_max")
            ]
            out[f["filter_key"]] = (min(ends), max(ends))
        except (KeyError, ValueError, TypeError):
            continue
    return out


def photometry_rows(doc: dict) -> list[dict]:
    """Flatten an OTTER document's photometry into per-row dicts"""
    waves = filter_wavelengths(doc)
    bands = filter_bands_kev(doc)
    rows = []
    for ids, ds in enumerate(doc.get("photometry") or []):
        n = len(ds.get("raw") or [])
        cols = {
            k: _as_list(ds.get(k), n)
            for k in (
                "raw",
                "raw_err",
                "raw_units",
                "date",
                "date_format",
                "filter_key",
                "obs_type",
                "upperlimit",
                *CORR_KEYS,
            )
        }
        for i in range(n):
            fk = cols["filter_key"][i]
            unit = cols["raw_units"][i]
            kind, system = unit_kind(unit)
            rows.append(
                {
                    "dataset": ids,
                    "obs_type": str(cols["obs_type"][i]).lower(),
                    "filter_key": str(fk),
                    "wave_nm": waves.get(fk),
                    "band_kev": bands.get(fk),
                    "mjd": to_mjd(cols["date"][i], cols["date_format"][i]),
                    "kind": kind,
                    "system": system,
                    "value": normalize_value(cols["raw"][i], unit),
                    "err": normalize_value(cols["raw_err"][i], unit),
                    "upperlimit": _flag(cols["upperlimit"][i]),
                    **{k: _flag(cols[k][i]) for k in CORR_KEYS},
                }
            )
    return rows


# ---------------------------------------------------------------------------
# matching


def _band_overlap(a: tuple, b: tuple) -> float:
    """Overlap of two energy bands as a fraction of their union, in log energy"""
    lo, hi = max(a[0], b[0]), min(a[1], b[1])
    if hi <= lo:
        return 0.0
    return math.log(hi / lo) / math.log(max(a[1], b[1]) / min(a[0], b[0]))


def _same_filter(g: dict, p: dict, tol: Tolerances) -> bool:
    if g["obs_type"] != p["obs_type"]:
        return False
    # X-ray: OTTER's effective wavelength conventions vary, so compare the bands
    if g["obs_type"] == "xray" and g.get("band_kev") and p.get("band_kev"):
        return _band_overlap(g["band_kev"], p["band_kev"]) >= 0.7
    if g["wave_nm"] and p["wave_nm"]:
        rel = tol.wave_rel.get(g["obs_type"], 0.05)
        return abs(g["wave_nm"] - p["wave_nm"]) <= rel * g["wave_nm"]
    return g["filter_key"].lower() == p["filter_key"].lower()


def match_rows(gold: list[dict], pred: list[dict], tol: Tolerances):
    """
    Greedily pair each gold row with the unused predicted row of the same filter
    that is closest in time (within tol.date_match_days). Returns (gold, pred)
    index pairs.
    """
    by_type = defaultdict(list)
    for j, p in enumerate(pred):
        if p["mjd"] is not None:
            by_type[p["obs_type"]].append((p["mjd"], j))
    for v in by_type.values():
        v.sort()
    keys = {k: [m for m, _ in v] for k, v in by_type.items()}

    used, pairs = set(), []
    order = sorted(
        (i for i, g in enumerate(gold) if g["mjd"] is not None),
        key=lambda i: gold[i]["mjd"],
    )
    for i in order:
        g = gold[i]
        cand = by_type.get(g["obs_type"], [])
        mjds = keys.get(g["obs_type"], [])
        lo = bisect.bisect_left(mjds, g["mjd"] - tol.date_match_days)
        hi = bisect.bisect_right(mjds, g["mjd"] + tol.date_match_days)
        best = None
        for mjd, j in cand[lo:hi]:
            if j in used or not _same_filter(g, pred[j], tol):
                continue
            dv = _value_distance(g, pred[j])
            key = (abs(mjd - g["mjd"]), dv)
            if best is None or key < best[0]:
                best = (key, j)
        if best is not None:
            used.add(best[1])
            pairs.append((i, best[1]))
    return pairs


def _value_distance(g, p):
    if g["value"] is None or p["value"] is None:
        return math.inf
    return abs(g["value"] - p["value"])


def _value_ok(g, p, tol: Tolerances, key="value") -> bool | None:
    """None when the two rows are not comparable (units/system differ)"""
    a, b = g[key], p[key]
    if a is None or b is None:
        return None
    if g["kind"] == "unknown" or p["kind"] == "unknown":
        # e.g. gold missing raw_units: compare as-is
        return math.isclose(a, b, rel_tol=tol.flux_rel, abs_tol=tol.mag_abs)
    if g["kind"] != p["kind"]:
        return None
    if g["kind"] == "mag":
        if g["system"] and p["system"] and g["system"] != p["system"]:
            return None
        lim = tol.mag_abs if key == "value" else tol.mag_err_abs
        return abs(a - b) <= lim
    rel = tol.flux_rel if key == "value" else tol.err_rel
    return math.isclose(a, b, rel_tol=rel, abs_tol=0)


def object_skycoord(doc_or_identity: dict) -> SkyCoord | None:
    """A gold identity's coordinate, or a document's default (else first) RA/Dec"""
    if "ra_deg" in doc_or_identity:
        return SkyCoord(
            doc_or_identity["ra_deg"], doc_or_identity["dec_deg"], unit="deg"
        )
    entries = sorted(
        doc_or_identity.get("coordinate") or [],
        key=lambda c: not _flag(c.get("default")),
    )
    coords = _coords({"coordinate": entries})
    return coords[0] if coords else None


def _norm_name(s: str) -> str:
    s = s.lower().replace(" ", "").replace("_", "")
    for prefix in ("at", "sn", "tde"):
        if s.startswith(prefix) and len(s) > len(prefix) and s[len(prefix)].isdigit():
            s = s[len(prefix) :]
    return s


def match_objects(gold: list[dict], pred: list[dict], tol: Tolerances):
    """Pair gold objects ({identity, otter}) with predicted OTTER documents"""
    pcoords = [object_skycoord(p) for p in pred]
    pnames = [
        {_norm_name(a["value"]) for a in p["name"].get("alias", [])}
        | {_norm_name(p["name"]["default_name"])}
        for p in pred
    ]
    used, pairs = set(), []
    for i, g in enumerate(gold):
        gc = object_skycoord(g["identity"])
        gn = {_norm_name(n) for n in g["identity"]["aliases"]} | {
            _norm_name(g["identity"]["default_name"])
        }
        best = None
        for j in range(len(pred)):
            if j in used:
                continue
            sep = (
                gc.separation(pcoords[j]).arcsec
                if gc is not None and pcoords[j] is not None
                else math.inf
            )
            if sep <= tol.object_sep_arcsec or gn & pnames[j]:
                if best is None or sep < best[0]:
                    best = (sep, j)
        if best is not None:
            used.add(best[1])
            pairs.append((i, best[1]))
    return pairs


# ---------------------------------------------------------------------------
# metadata


def _redshifts(doc):
    out = []
    for d in doc.get("distance") or []:
        if d.get("distance_type") == "redshift":
            try:
                out.append(float(d["value"]))
            except (TypeError, ValueError):
                pass
    return out


def _coords(doc):
    out = []
    for c in doc.get("coordinate") or []:
        try:
            if c.get("ra") is not None and c.get("dec") is not None:
                out.append(
                    SkyCoord(
                        c["ra"],
                        c["dec"],
                        unit=(c.get("ra_units", "deg"), c.get("dec_units", "deg")),
                    )
                )
        except Exception:
            pass
    return out


def _classes(doc):
    from otter.io.transient import _fuzzy_class_root

    vals = (doc.get("classification") or {}).get("value", [])
    return {_fuzzy_class_root(str(v["object_class"])) for v in vals}


def _discovery_mjds(doc):
    out = []
    for d in doc.get("date_reference") or []:
        if d.get("date_type") == "discovery":
            m = to_mjd(d.get("value"), d.get("date_format"))
            if m is not None:
                out.append(m)
    return out


def score_metadata(g: dict, p: dict, tol: Tolerances) -> dict:
    """Each gold metadata item scores 1 if any predicted item agrees with it"""
    res = defaultdict(lambda: [0, 0])  # name -> [correct, total]
    pc = _coords(p)
    for c in _coords(g):
        res["coordinate"][1] += 1
        res["coordinate"][0] += any(
            c.separation(x).arcsec <= tol.coord_arcsec for x in pc
        )
    pz = _redshifts(p)
    for z in _redshifts(g):
        res["redshift"][1] += 1
        res["redshift"][0] += any(abs(z - x) <= tol.redshift_abs for x in pz)
    pcl = _classes(p)
    for c in _classes(g):
        res["classification"][1] += 1
        res["classification"][0] += c in pcl
    pd_ = _discovery_mjds(p)
    for m in _discovery_mjds(g):
        res["discovery_date"][1] += 1
        res["discovery_date"][0] += any(abs(m - x) <= tol.discovery_days for x in pd_)
    return dict(res)


# ---------------------------------------------------------------------------
# provenance


def score_provenance(pred_docs: list[dict]) -> dict:
    """Coverage and completeness of provenance on predicted entries"""
    out = defaultdict(int)
    for doc in pred_docs:
        entries = list(doc.get("photometry") or [])
        entries += list(doc.get("coordinate") or [])
        entries += list(doc.get("distance") or [])
        entries += list(doc.get("date_reference") or [])
        entries += list(doc.get("host") or [])
        entries += list((doc.get("classification") or {}).get("value", []))
        entries += list(doc.get("name", {}).get("alias", []))
        for e in entries:
            out["entries"] += 1
            prov = e.get("provenance") or []
            out["entries_with_provenance"] += bool(prov)
            for item in prov:
                out["items"] += 1
                status = item.get("status")
                out[f"status_{status}"] += 1
                if status == "inferred":
                    out["inferred_with_quote"] += bool(item.get("quote"))
                if status == "derived":
                    out["derived_with_method"] += bool(item.get("method"))
    return dict(out)


# ---------------------------------------------------------------------------
# per-case and aggregate scoring


def _new_counts():
    return defaultdict(int)


def score_case(gold: list[dict], pred: list[dict], tol: Tolerances) -> dict:
    c = _new_counts()
    meta = defaultdict(lambda: [0, 0])
    c["gold_objects"] = len(gold)
    c["pred_objects"] = len(pred)
    obj_pairs = match_objects(gold, pred, tol)
    c["matched_objects"] = len(obj_pairs)
    matched_pred = {j for _, j in obj_pairs}

    for gi, g in enumerate(gold):
        c["gold_rows"] += len(photometry_rows(g["otter"]))
    for pj, p in enumerate(pred):
        n = len(photometry_rows(p))
        c["pred_rows"] += n
        if pj not in matched_pred:
            c["extra_rows"] += n

    for gi, pj in obj_pairs:
        grows = photometry_rows(gold[gi]["otter"])
        prows = photometry_rows(pred[pj])
        pairs = match_rows(grows, prows, tol)
        c["matched_rows"] += len(pairs)
        c["extra_rows"] += len(prows) - len(pairs)
        for i, j in pairs:
            g, p = grows[i], prows[j]
            c["date_exact"] += abs(g["mjd"] - p["mjd"]) <= tol.date_exact_days
            ok = _value_ok(g, p, tol)
            if ok is None:
                c["value_incomparable"] += 1
            else:
                c["value_scored"] += 1
                c["value_correct"] += ok
            ok = _value_ok(g, p, tol, key="err")
            if ok is not None and not g["upperlimit"]:
                c["err_scored"] += 1
                c["err_correct"] += ok
            if g["kind"] == "mag" and p["kind"] == "mag":
                if g["system"] and p["system"]:
                    c["mag_system_scored"] += 1
                    c["mag_system_correct"] += g["system"] == p["system"]
            if g["upperlimit"] is not None:
                c["upperlimit_scored"] += 1
                c["upperlimit_correct"] += g["upperlimit"] == bool(p["upperlimit"])
            for k in CORR_KEYS:
                if g[k] is None:
                    continue
                c[f"{k}_scored"] += 1
                if p[k] is None:
                    c[f"{k}_abstained"] += 1
                else:
                    c[f"{k}_correct"] += g[k] == p[k]

        for k, (ok, tot) in score_metadata(gold[gi]["otter"], pred[pj], tol).items():
            meta[k][0] += ok
            meta[k][1] += tot
    for gi in set(range(len(gold))) - {i for i, _ in obj_pairs}:
        for k, (_, tot) in score_metadata(gold[gi]["otter"], {}, tol).items():
            meta[k][1] += tot

    for k, (ok, tot) in meta.items():
        c[f"meta_{k}_correct"] += ok
        c[f"meta_{k}_total"] += tot
    for k, v in score_provenance(pred).items():
        c[f"prov_{k}"] += v
    return dict(c)


def score_triage(cases: dict, triage: dict) -> dict:
    """Per-label confusion counts, plus 'in_scope' (all four labels true)"""
    out = {}
    all_cases = cases["positives"] + cases["negatives"]
    for key in (*TRIAGE_KEYS, "in_scope"):
        tp = fp = fn = tn = missing = 0
        for case in all_cases:
            pred = triage.get(case["id"])
            if pred is None:
                missing += 1
                continue
            if key == "in_scope":
                truth = all(case["triage"][k] for k in TRIAGE_KEYS)
                guess = all(bool(pred.get(k)) for k in TRIAGE_KEYS)
            else:
                truth, guess = case["triage"][key], bool(pred.get(key))
            tp += truth and guess
            fp += (not truth) and guess
            fn += truth and not guess
            tn += (not truth) and not guess
        out[key] = dict(tp=tp, fp=fp, fn=fn, tn=tn, missing=missing)
        out[key]["precision"] = _ratio(tp, tp + fp)
        out[key]["recall"] = _ratio(tp, tp + fn)
    return out


def _ratio(a, b):
    return a / b if b else None


def summarize(counts: dict) -> dict:
    """Turn summed counts into the headline rates"""
    s = {
        "object_recall": _ratio(
            counts.get("matched_objects", 0), counts.get("gold_objects", 0)
        ),
        "row_recall": _ratio(counts.get("matched_rows", 0), counts.get("gold_rows", 0)),
        "extra_rows": counts.get("extra_rows", 0),
        "value_accuracy": _ratio(
            counts.get("value_correct", 0), counts.get("value_scored", 0)
        ),
        "value_incomparable": counts.get("value_incomparable", 0),
        "err_accuracy": _ratio(
            counts.get("err_correct", 0), counts.get("err_scored", 0)
        ),
        "date_exact": _ratio(
            counts.get("date_exact", 0), counts.get("matched_rows", 0)
        ),
        "mag_system_accuracy": _ratio(
            counts.get("mag_system_correct", 0), counts.get("mag_system_scored", 0)
        ),
        "upperlimit_accuracy": _ratio(
            counts.get("upperlimit_correct", 0), counts.get("upperlimit_scored", 0)
        ),
    }
    for k in CORR_KEYS:
        scored = counts.get(f"{k}_scored", 0)
        abst = counts.get(f"{k}_abstained", 0)
        s[f"{k}_accuracy"] = _ratio(counts.get(f"{k}_correct", 0), scored - abst)
        s[f"{k}_coverage"] = _ratio(scored - abst, scored)
    for k in ("coordinate", "redshift", "classification", "discovery_date"):
        s[f"{k}_accuracy"] = _ratio(
            counts.get(f"meta_{k}_correct", 0), counts.get(f"meta_{k}_total", 0)
        )
    s["provenance_coverage"] = _ratio(
        counts.get("prov_entries_with_provenance", 0), counts.get("prov_entries", 0)
    )
    s["inferred_with_quote"] = _ratio(
        counts.get("prov_inferred_with_quote", 0), counts.get("prov_status_inferred", 0)
    )
    s["derived_with_method"] = _ratio(
        counts.get("prov_derived_with_method", 0), counts.get("prov_status_derived", 0)
    )
    s["quotes_verified"] = _ratio(
        counts.get("quotes_verified", 0), counts.get("quotes_total", 0)
    )
    return s


def load_gold(gold_dir: Path, case_id: str) -> list[dict]:
    return [json.load(open(f)) for f in sorted((gold_dir / case_id).glob("*.json"))]


def load_pred(pred_dir: Path, case_id: str) -> list[dict]:
    d = pred_dir / case_id
    if not d.exists():
        return []
    return [
        json.load(open(f))
        for f in sorted(d.glob("*.json"))
        if f.name != "quote_checks.json"
    ]


def score_run(
    pred_dir, gold_dir="eval/gold", cases_path="eval/cases.yaml", tol=None, only=None
):
    """only: score just these case ids (a run over a subset of the cases)"""
    tol = tol or Tolerances()
    pred_dir, gold_dir = Path(pred_dir), Path(gold_dir)
    cases = yaml.safe_load(open(cases_path))
    if only:
        unknown = set(only) - {c["id"] for c in cases["positives"] + cases["negatives"]}
        if unknown:
            raise ValueError(f"unknown case ids: {sorted(unknown)}")
        cases = {k: [c for c in v if c["id"] in only] for k, v in cases.items()}
    per_case, total = {}, defaultdict(int)
    for case in cases["positives"]:
        counts = score_case(
            load_gold(gold_dir, case["id"]), load_pred(pred_dir, case["id"]), tol
        )
        qc = pred_dir / case["id"] / "quote_checks.json"
        if qc.exists():
            q = json.load(open(qc))
            counts["quotes_verified"] = q.get("verified", 0)
            counts["quotes_total"] = q.get("total", 0)
        per_case[case["id"]] = {"counts": counts, "summary": summarize(counts)}
        for k, v in counts.items():
            total[k] += v

    report = {"overall": summarize(total), "counts": dict(total), "cases": per_case}
    triage_path = pred_dir / "triage.json"
    if triage_path.exists():
        report["triage"] = score_triage(cases, json.load(open(triage_path)))
    return report


def _fmt(v):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pred", required=True)
    parser.add_argument("--gold", default="eval/gold")
    parser.add_argument("--cases", default="eval/cases.yaml")
    parser.add_argument("--json", help="write the full report here")
    parser.add_argument(
        "--case", action="append", help="score only this case id (repeatable)"
    )
    args = parser.parse_args(argv)

    report = score_run(args.pred, args.gold, args.cases, only=args.case)
    print("overall")
    for k, v in report["overall"].items():
        print(f"  {k:24s} {_fmt(v)}")
    if "triage" in report:
        print("triage")
        for k, v in report["triage"].items():
            print(
                f"  {k:24s} precision {_fmt(v['precision'])}  "
                f"recall {_fmt(v['recall'])}  missing {v['missing']}"
            )
    print("per case: object_recall / row_recall / value_accuracy")
    for cid, r in report["cases"].items():
        s = r["summary"]
        print(
            f"  {cid:24s} {_fmt(s['object_recall'])} / {_fmt(s['row_recall'])}"
            f" / {_fmt(s['value_accuracy'])}"
        )
    if args.json:
        with open(args.json, "w") as f:
            json.dump(report, f, indent=1)


if __name__ == "__main__":
    main()
