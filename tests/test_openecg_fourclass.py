from pathlib import Path

import numpy as np
import pytest

from ai_model import pipeline
from ai_model.inference import openecg_fourclass as four_class
from ai_model.inference.factory import load_classifier
from test_api_flow import account, wait_task


def fake_readout(monkeypatch, winner):
    params = {'mean': np.zeros(128), 'scale': np.ones(128),
              'coef': np.zeros((4, 128)), 'intercept': np.zeros(4),
              'class_bias': np.array([float(label == winner) for label in four_class.LABELS])}
    monkeypatch.setattr(four_class, '_load_assets', lambda: params)
    monkeypatch.setattr(four_class, 'features', lambda _: (np.zeros((1, 128)), None))


@pytest.mark.parametrize('winner', four_class.LABELS)
def test_frozen_readout_returns_each_class_with_centered_scope(monkeypatch, winner):
    fake_readout(monkeypatch, winner)
    raw = np.arange(7000, dtype=np.float32) / 1000

    def features(windows):
        np.testing.assert_array_equal(windows[0], raw[1000:6000])
        return np.zeros((1, 128)), None

    monkeypatch.setattr(four_class, 'features', features)
    model = load_classifier(four_class.MODEL_TYPE)
    prediction = model.predict({'waveform': [0] * 7000, 'waveform_raw_mV': raw.tolist(),
                                'sample_rate_hz': 500, 'unit': 'mV'})
    assert prediction['label'] == winner
    assert prediction['display_label'] == four_class.DISPLAY_LABELS[winner]
    assert prediction['confidence'] is None
    assert prediction['class_scores'][winner] == 1.0
    assert prediction['analysis_scope']['start_sec'] == 2
    assert prediction['analysis_scope']['end_sec'] == 12
    assert not prediction['analysis_scope']['full_record_covered']
    flags = prediction['rhythm_dimensions']['conduction']['flags']
    assert flags == ([winner] if winner in {'avb', 'bbb'} else [])


@pytest.mark.parametrize(('count', 'rate', 'status'), [
    (4999, 500, 'skipped_quality'),
    (5000, 250, 'model_unavailable'),
    (5000, 500, 'skipped_quality'),
])
def test_invalid_windows_return_status_without_loading_weights(monkeypatch, count, rate, status):
    def unexpected_load():
        pytest.fail('invalid input must be rejected before loading weights')

    monkeypatch.setattr(four_class, '_load_assets', unexpected_load)
    prediction = load_classifier(four_class.MODEL_TYPE).predict(
        {'waveform': [0] * count, 'sample_rate_hz': rate, 'unit': 'mV'})
    assert prediction['status'] == status
    assert prediction['label'] is None


def test_four_class_upload_and_reanalysis_persist_the_selected_model(client, monkeypatch):
    fake_readout(monkeypatch, 'avb')
    monkeypatch.setattr(pipeline._QUALITY_COACH, 'assess', lambda *_: {
        'status': 'basic_checks_passed', 'score': 90,
    })
    monkeypatch.setattr(pipeline._R_PEAK_DETECTOR, 'detect', lambda *_: {
        'count': 0, 'events': [], 'heart_rate': {},
    })
    headers = account(client, 'four-class-owner')
    csv = Path(__file__).resolve().parents[1] / 'csv' / 'ptbxl_00001_lead_II_500Hz_10s.csv'
    upload = client.post('/api/v1/analyze/ecg', headers=headers,
                         files={'file': (csv.name, csv.read_bytes())},
                         data={'sample_rate_hz': 500, 'model_type': four_class.MODEL_TYPE})
    assert upload.status_code == 202
    task = wait_task(client, headers, upload.json()['id'])
    assert task['status'] == 'completed'
    record_id = task['record_id']
    result = client.get(f'/api/v1/records/{record_id}', headers=headers).json()['result']
    assert result['prediction']['label'] == 'avb'
    assert result['prediction']['model_version'] == four_class.MODEL_VERSION
    assert result['prediction']['analysis_scope']['full_record_covered']
    assert result['prediction']['model_asset']['sha256'] == four_class.READOUT_SHA256
    assert result['rhythm_analysis']['conduction_flags'] == ['avb']
    assert result['safety']['level'] == 'needs_review'
    assert result['beat_analysis']['status'] in {'r_peak_only', 'model_unavailable'}
    assert '房室传导阻滞组' in result['prediction']['explanation_detail']['summary']

    fake_readout(monkeypatch, 'bbb')
    response = client.post(f'/api/v1/records/{record_id}/reanalyze', headers=headers,
                           json={'model_type': four_class.MODEL_TYPE})
    assert response.status_code == 202
    rerun = wait_task(client, headers, response.json()['id'])
    assert rerun['status'] == 'completed' and rerun['record_id'] != record_id
    assert rerun['record']['result']['prediction']['label'] == 'bbb'

def test_joint_model_uses_both_paths(client, monkeypatch):
    fake_readout(monkeypatch, 'bbb')
    monkeypatch.setattr(pipeline._QUALITY_COACH, 'assess', lambda *_: {
        'status': 'basic_checks_passed', 'score': 90})
    from ai_model.inference.edge_adapter import EdgeClassifier

    def fake_cnn(self, processed):
        assert self.kind == 'cnn'
        return dict(status='classified', model_version='CNN-H27-fold0', beats={'items': [
            dict(r_sample500=500, r_seconds=1.0, label='V', valid=True),
            dict(r_sample500=1000, r_seconds=2.0, label='UNCLASSIFIED', valid=False),
        ]})

    monkeypatch.setattr(EdgeClassifier, 'predict', fake_cnn)
    headers = account(client, 'joint-owner')
    csv = Path(__file__).resolve().parents[1] / 'csv' / 'ptbxl_00001_lead_II_500Hz_10s.csv'
    mode = 'openecg_fourclass_cnn'
    upload = client.post('/api/v1/analyze/ecg', headers=headers,
                         files={'file': (csv.name, csv.read_bytes())},
                         data={'sample_rate_hz': 500, 'model_type': mode})
    assert upload.status_code == 202
    task = wait_task(client, headers, upload.json()['id'])
    assert task['status'] == 'completed'
    record_id = task['record_id']
    result = client.get(f'/api/v1/records/{record_id}', headers=headers).json()['result']
    assert result['model_type'] == mode
    assert result['beat_analysis']['counts']['pvc'] == 1
    assert result['beat_analysis']['counts']['unknown'] == 1
    assert result['prediction']['beat_model']['requested'] == 'cnn'
    assert result['prediction']['label'] == 'bbb'
    response = client.post(f'/api/v1/records/{record_id}/reanalyze', headers=headers,
                           json={'model_type': mode})
    assert response.status_code == 202
    rerun = wait_task(client, headers, response.json()['id'])
    assert rerun['status'] == 'completed'
    assert rerun['record']['result']['model_type'] == mode
