"""Consolidate saved model outputs without changing their original labels or scores."""
from math import isfinite

RHYTHMS = {'sinus', 'afib', 'afl', 'ventricular', 'paced', 'other'}
CONDUCTION = {'avb', 'bbb'}


def _span(row):
    start, end = row.get('start_sec'), row.get('end_sec')
    if all(isinstance(v, (float, int)) and isfinite(v) for v in (start, end)) and 0 <= start < end:
        return [start, end]


def _pick(data, keys):
    return {k: data[k] for k in keys.split() if data.get(k) is not None}


def integrate(prediction, evidence, mode):
    """One canonical count per beat, one entry per finding, independent time scopes."""
    rhythm = evidence.get('rhythm_analysis') or {}
    beats = evidence.get('beat_analysis') or {}
    rate = evidence.get('rate_analysis') or {}
    resp = evidence.get('respiration_analysis') or {}
    quality = evidence.get('quality') or {}
    joint = prediction.get('joint_analysis') or {}
    central = joint.get('central_fourclass') or {}
    central_only = mode in ('openecg_fourclass', 'openecg_fourclass_cnn')
    if central_only:
        central = prediction
    windows = prediction.get('rhythm_windows') or rhythm.get('windows') or []
    findings = {}
    conflicts = []

    def add(label, source):
        if label in RHYTHMS or label in CONDUCTION:
            sources = findings.setdefault(label, [])
            if source not in sources:
                sources.append(source)

    if not central_only and rhythm.get('status') == 'classified':
        for code in [rhythm.get('primary'), *(rhythm.get('observed') or []),
                     *(rhythm.get('conduction_flags') or [])]:
            add(code, 'standard')
        for w in windows:
            add(w.get('raw_label'), 'standard')
    scope = _span(central.get('analysis_scope') or {})
    center = central.get('label') if central.get('status') == 'classified' else None
    add(center, 'central')
    # Compare only equal windows. A global summary may describe a different episode.
    if scope and not central_only and rhythm.get('status') == 'classified':
        for w in windows:
            other = w.get('raw_label')
            if _span(w) != scope or center == other:
                continue
            pair = {center, other}
            if pair == {'sinus', 'afib'} or pair == CONDUCTION:
                conflicts.append(dict(dimension='rhythm' if center in RHYTHMS else 'conduction',
                                      window=scope, standard=other, central=center))
                break

    model = prediction.get('beat_model') or {}
    agreement = model.get('agreement') or prediction.get('agreement') or {}
    disagreement = (joint.get('beat_review') or {}).get('disagree_count', agreement.get('disagree_count', 0))
    if disagreement:
        conflicts.append(dict(dimension='beats', count=disagreement))
    counts = _pick(beats.get('counts') or {}, 'normal pac pvc fusion paced unknown')
    if beats.get('source') == 'edge_hgb' and 'pvc' in counts:
        counts['VF'] = counts.pop('pvc')
    intervals = prediction.get('intervals_ms') or (evidence.get('measurements') or {}).get('intervals_ms')
    if not intervals and windows:
        from ai_model.inference.openecg_adapter import OpenEcgClassifier
        valid = [w for w in windows if w.get('raw_label')]
        if valid:
            intervals = OpenEcgClassifier._primary_window(valid).get('intervals_ms')
    timings = {k: v for k, v in _pick(intervals or {}, 'pr qrs_duration qt p_duration t_duration').items()
               if isinstance(v, (float, int)) and isfinite(v) and v > 0}
    return {
        'dimensions': {
            'rate': _pick(rate, 'average_bpm min_bpm max_bpm rr_mean_ms rr_cv regularity result'),
            'beats': {**_pick(beats, 'status source total model_version'), 'counts': counts,
                      'review_status': (joint.get('beat_review') or {}).get('status')},
            'rhythm': {k: v for k, v in findings.items() if k in RHYTHMS},
            'conduction': {k: v for k, v in findings.items() if k in CONDUCTION},
            'intervals_ms': timings,
            'respiration': _pick(resp, 'status rate_bpm cycle_count'),
            'quality': _pick(quality, 'status score grade reason_codes'),
        },
        'central_window': scope,
        'central_status': central.get('status'),
        'central_source': central.get('source'),
        'standard_status': None if central_only else rhythm.get('status'),
        'conflicts': conflicts,
    }
