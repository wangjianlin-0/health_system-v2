from ai_model.evidence_integration import integrate
from ai_model.explanation.generator import _report_input


def combine(standard='sinus', center='sinus', start=25):
    pred = {'rhythm_windows': [{'start_sec': start, 'end_sec': start+10, 'raw_label': standard,
                                 'intervals_ms': {'pr': 123, 'qt': None}}],
            'joint_analysis': {'central_fourclass': {'label': center, 'status': 'classified',
                                'analysis_scope': {'start_sec': 25, 'end_sec': 35}},
                               'beat_review': {'disagree_count': 2}}}
    ev = {'rhythm_analysis': {'status': 'classified'},
          'beat_analysis': {'total': 5, 'counts': {'normal': 4, 'unknown': 1},
                            'events': ['private']}}
    return integrate(pred, ev, 'all')


def test_dedup_and_report():
    data = combine()
    d = data['dimensions']
    assert len(d) == 7 and d['rhythm'] == {'sinus': ['standard', 'central']}
    assert d['beats']['total'] == 5 and d['intervals_ms'] == {'pr': 123}
    assert data['conflicts'] == [{'dimension': 'beats', 'count': 2}]
    report = _report_input({'integrated': data, 'joint_analysis': {'private': 1}})
    assert 'private' not in str(report) and report['dimensions'] == d


def test_scope_and_complement():
    data = combine(center='bbb')
    assert data['dimensions']['conduction'] == {'bbb': ['central']}
    assert data['dimensions']['rhythm'] == {'sinus': ['standard']}
    assert len(data['conflicts']) == len(combine(center='afib', start=20)['conflicts']) == 1
    assert combine(center='afib')['conflicts'][0]['dimension'] == 'rhythm'
    assert combine('avb','bbb')['conflicts'][0]['dimension'] == 'conduction'


def test_missing():
    d = integrate({}, {}, None)
    assert not d['conflicts'] and not d['dimensions']['rhythm']
    assert not d['dimensions']['intervals_ms']
