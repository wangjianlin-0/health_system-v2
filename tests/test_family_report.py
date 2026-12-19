import pytest
from ai_model.explanation.family_report import TITLES, validate_family, local_sections


def demo():
    d = dict(rate=dict(average_bpm=71, min_bpm=62, max_bpm=82, rr_mean_ms=845, regularity='regular'),
             beats=dict(total=70, counts=dict(normal=65, pac=1, pvc=3, unknown=1)),
             rhythm=dict(sinus=['standard']), conduction=dict(bbb=['standard','central']),
             intervals_ms=dict(pr=160, qt=410, qrs_duration=136, p_duration=106, t_duration=170),
             respiration=dict(rate_bpm=15, cycle_count=14),
             quality=dict(status='basic_checks_passed', score=86))
    return dict(integrated=dict(dimensions=d, central_window=[25,35],
                conflicts=[dict(dimension='beats',count=4)]),joint_analysis={'demo':True},
                safety=dict(level='needs_review',urgent=False))


def test_family():
    data=demo()['integrated']
    parts={s['key']:s['text'] for s in local_sections(data)}
    assert len(validate_family({'family_sections':parts},data)) == 7
    for bad in ('分类合计有差异','不算紧急','房性早搏'):
        with pytest.raises(ValueError):
            validate_family({'family_sections':dict(parts,rate=bad)},data)
    safe = validate_family({'family_sections':dict(parts, rate='平均 999 次')}, data)
    assert '999' not in str(safe) and safe[0]['local']
    assert validate_family({'family_sections':dict(parts, beats=parts['beats']+'不是漏算。')},data)
    parts.pop('quality')
    with pytest.raises(ValueError):
        validate_family({'family_sections':parts},data)
