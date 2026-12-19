from pathlib import Path
import pytest
from ai_model import pipeline
from ai_model.inference.edge_adapter import EdgeClassifier
from test_api_flow import account, wait_task


@pytest.mark.parametrize('mode', ['all', 'all_with_fourclass', 'standard_trio'])
def test_auto_upload_and_reanalysis(client, monkeypatch, mode):
    options = {} if mode == 'all' else {'model_type': mode}
    calls = []
    monkeypatch.setattr(pipeline._QUALITY_COACH, 'assess', lambda *_: {'status': 'good', 'score': 90})
    monkeypatch.setattr(pipeline, 'generate_explanation', lambda e: {'summary': 'ok'})

    def model(kind, data):
        calls.append(kind)
        if kind == 'ensemble':
            return pipeline.load_classifier(kind).predict(data)
        return {'status': 'classified', 'label': 'bbb' if kind == 'openecg_fourclass' else 'normal',
                'model_version': kind, 'display_label': 'screen'}

    def edge(self, data):
        calls.append(self.kind)
        return dict(status='classified', model_version=self.model_version, beats={'items': [
            dict(r_sample500=500, r_seconds=1., valid=True, label='N' if self.kind == 'cnn' else 'S'),
            dict(r_sample500=1000, r_seconds=2., valid=False, label='UNCLASSIFIED')]})

    monkeypatch.setattr(pipeline, '_run_model', model)
    monkeypatch.setattr(EdgeClassifier, 'predict', edge)
    headers = account(client, 'auto-owner')
    csv = Path(__file__).resolve().parents[1] / 'csv' / 'ptbxl_00001_lead_II_500Hz_10s.csv'
    response = client.post('/api/v1/analyze/ecg', headers=headers,
                           files={'file': (csv.name, csv.read_bytes())}, data={'sample_rate_hz': 500, **options})
    for i in range(2):
        task = wait_task(client, headers, response.json()['id'])
        assert task['status'] == 'completed'
        result = task['record']['result']
        assert result['model_type'] == mode
        extra = {'all': ['openecg_distilled'], 'all_with_fourclass': ['openecg_fourclass'], 'standard_trio': []}[mode]
        assert calls == ['openecg', *extra, 'ensemble', 'cnn', 'hgb']
        summary = result['prediction']['evidence']['joint_analysis']
        if mode == 'all':
            assert summary['central_fourclass']['source'] == 'openecg_distilled'
        elif mode == 'all_with_fourclass':
            assert summary['central_fourclass']['label'] == 'bbb'
            assert result['safety']['level'] == 'needs_review'
        else:
            assert 'central_fourclass' not in summary
        assert summary['beat_review']['disagree_count'] == 1
        assert summary['beat_review']['agree_count'] == 0
        if not i:
            calls.clear()
            response = client.post('/api/v1/records/' + task['record_id'] + '/reanalyze', headers=headers, json=options)


def test_quality_only_no_classification_or_report(monkeypatch):
    monkeypatch.setattr(pipeline, '_run_model', lambda *_: pytest.fail('classified'))
    monkeypatch.setattr(pipeline, 'generate_explanation', lambda *_: pytest.fail('report'))
    result = pipeline.analyze(dict(samples=[0.1, 0.2, 0.3, 0.2] * 1250,
                                   sample_rate_hz=500, unit='mV', model_type='none'))
    assert result['prediction']['explanation_detail']['provider'] == 'quality_only'
