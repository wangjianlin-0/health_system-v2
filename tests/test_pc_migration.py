import math
import struct
import time

import pytest

from ai_model.inference.edge_adapter import EdgeClassifier
from hardware.realtime import Acquisition, Frames
from test_api_flow import account, wait_task


def frame(format='document_34', code=1234):
    count = 4 if format == 'document_34' else 1
    return b'\xaa\xbb' + b''.join(struct.pack('>II', 8388608 - i, 8388608 + code + i) for i in range(count))


@pytest.mark.parametrize('format,count', [('document_34', 4), ('source_10', 1)])
def test_fragmented_bluetooth_alignment_and_strict_error(format, count):
    parser = Frames(format)
    data = b'noise' + frame(format) * 6
    rows = []
    for i in range(0, len(data), 7):
        rows.extend(parser.feed(data[i:i + 7]))
    assert len(rows) == count * 6
    assert rows[0] == (0, 1234)
    assert parser.skipped == 5
    with pytest.raises(ValueError):
        parser.feed(b'\x00' + frame(format))


def test_bluetooth_capture_ownership_and_persistence(tmp_path):
    class Serial:
        def __init__(self, *_):
            self.count = 0
            self.closed = False
        def read(self, _):
            self.count += 1
            return frame() * 4 if self.count == 1 else b''
        def close(self):
            self.closed = True
    manager = Acquisition()
    capture = manager.start('owner', 'COM9', 115200, 'document_34', 'hgb', tmp_path, serial_factory=Serial)
    session = manager.get('owner', capture['id'])
    deadline = time.monotonic() + 2
    while not session.values and time.monotonic() < deadline:
        time.sleep(.01)
    with pytest.raises(LookupError):
        manager.get('other', capture['id'])
    with pytest.raises(ValueError):
        manager.start('other', 'COM8', 115200, 'document_34', 'cnn', tmp_path, serial_factory=Serial)
    manager.shutdown()
    assert session.reader.closed
    signal = session.signal()
    assert len(signal['samples']) == 16
    assert signal['samples'][0] == pytest.approx(1234 * 2420 / (6 * 8388608))
    assert signal['respiration_waveform'][:4] == [1.5, 0.5, -0.5, -1.5]
    assert signal['respiration_sample_rate_hz'] == 500
    assert signal['acquisition']['source_dropped_samples'] is None
    assert (session.directory / 'capture.bin').read_bytes() == frame() * 4
    assert '8389842' in (session.directory / 'samples.csv').read_text()


def test_live_respiration_preview_uses_recent_samples_and_preserves_full_signal(tmp_path, monkeypatch):
    from hardware import realtime

    count = 35 * 500
    respiration_codes = [round(4000 * math.sin(2 * math.pi * i / 2000)) for i in range(count)]
    body = b''.join(b'\xaa\xbb' + struct.pack('>II', 8388608 + resp, 8390000)
                    for resp in respiration_codes)

    class Serial:
        def __init__(self, *_):
            self.offset = 0

        def read(self, size):
            chunk = body[self.offset:self.offset + size]
            self.offset += len(chunk)
            return chunk

        def close(self):
            pass

    class Analyzer:
        def analyze(self, signal):
            assert 20 * 500 <= len(signal['respiration_waveform']) <= 30 * 500
            assert signal['respiration_sample_rate_hz'] == 500
            return {'status': 'good', 'cycle_count': 6, 'rate_bpm': 15.0}

    monkeypatch.setattr(realtime, 'RespirationAnalyzer', Analyzer)
    monkeypatch.setattr(EdgeClassifier, 'predict', lambda *_: {'status': 'model_unavailable'})
    manager = Acquisition()
    capture = manager.start('resp-preview', 'COM9', 115200, 'source_10', 'cnn',
                            tmp_path, serial_factory=Serial)
    session = manager.get('resp-preview', capture['id'])
    try:
        deadline = time.monotonic() + 4
        preview = session.snapshot()
        while ((preview['sample_count'] != count or preview['respiration']['rate_bpm'] is None)
               and time.monotonic() < deadline):
            time.sleep(.02)
            preview = session.snapshot()
        respiration = preview['respiration']
        assert preview['status'] == 'running'
        assert respiration['rate_bpm'] == 15.0
        assert respiration['status'] == 'ready'
        assert respiration['display_sample_rate_hz'] == 25
        assert len(respiration['points']) == 30 * 25
        assert 5 < respiration['points'][0]['t'] < 5.1
        assert 34.9 < respiration['points'][-1]['t'] < 35
        assert max(point['v'] for point in respiration['points']) > 3000
        session.stop()
        session.respiration_thread.join(timeout=2)
        assert session.snapshot()['respiration']['analyzed_through_sec'] == 35
        signal = session.signal()
        assert len(signal['respiration_waveform']) == len(signal['samples']) == count
        assert signal['respiration_unit'] == 'adc_counts_relative'
    finally:
        manager.shutdown()
        session.respiration_thread.join(timeout=2)


def test_explicit_models_keep_input_contract():
    for kind in ('cnn', 'hgb'):
        result = EdgeClassifier(kind).predict(dict(waveform=[0.] * 1000, unit='mV', sample_rate_hz=250))
        assert result['status'] == 'model_unavailable'
        assert result['label'] is None


def test_csv_model_selection_and_reanalysis_persist(client, monkeypatch):
    import ai_model.pipeline as pipeline
    class Model:
        def __init__(self, kind):
            self.kind = kind
        def predict(self, _):
            return dict(status='classified', label=self.kind, confidence=None, model_version=self.kind)
    monkeypatch.setattr(pipeline, 'load_classifier', Model)
    headers = account(client, 'pc-course')
    text = 'value\n' + '\n'.join(str((i % 20) * .01) for i in range(1500))
    response = client.post('/api/v1/analyze/ecg', headers=headers,
        files={'file': ('synthetic.csv', text)}, data={'sample_rate_hz': 500, 'model_type': 'cnn'})
    assert response.status_code == 202
    task = wait_task(client, headers, response.json()['id'])
    record = task['record']
    assert record['result']['prediction']['label'] == 'cnn'
    response = client.post(f"/api/v1/records/{record['id']}/reanalyze", headers=headers, json={'model_type': 'hgb'})
    assert response.status_code == 202
    assert wait_task(client, headers, response.json()['id'])['record']['result']['prediction']['label'] == 'hgb'
    assert client.post('/api/v1/analyze/ecg', headers=headers,
        files={'file': ('synthetic.csv', text)}, data={'sample_rate_hz': 500, 'model_type': 'bad'}).status_code == 400
    assert client.get('/api/v1/acquisition/ports').status_code == 401


def test_no_empty_session_blocks_reconnection(tmp_path):
    manager = Acquisition()
    class EmptySerial:
        def __init__(self, *_): pass
        def read(self, _): return b''
        def close(self): pass
    capture = manager.start('owner', 'COM9', 115200, 'source_10', 'cnn', tmp_path, serial_factory=EmptySerial)
    manager.get('owner', capture['id']).stop()
    manager.start('owner', 'COM9', 115200, 'source_10', 'cnn', tmp_path, serial_factory=EmptySerial)
    manager.shutdown()


def test_capture_api_save_once_and_raw_file(client, monkeypatch, tmp_path):
    from app.api import acquisition as api
    manager = Acquisition()
    monkeypatch.setattr(api, 'acquisition', manager)
    class Serial:
        def __init__(self, *_): self.sent = False
        def read(self, _):
            if not self.sent:
                self.sent = True
                return frame() * 10
            return b''
        def close(self): pass
    owner, other = account(client, 'capture-owner'), account(client, 'capture-other')
    # Obtain the real owner ID through the existing identity service.
    from app.services.family import authenticate
    owner_id = authenticate(owner['Authorization'].split(' ')[1])
    capture = manager.start(owner_id, 'COM9', 115200, 'document_34', 'hgb', tmp_path, serial_factory=Serial)
    sid = capture['id']
    time.sleep(.05)
    assert client.get('/api/v1/acquisition/sessions/' + sid, headers=other).status_code == 404
    assert client.post('/api/v1/acquisition/sessions/' + sid + '/save', headers=owner).status_code == 400
    assert client.post('/api/v1/acquisition/sessions/' + sid + '/stop', headers=owner).status_code == 200
    saved = client.post('/api/v1/acquisition/sessions/' + sid + '/save', headers=owner)
    assert saved.status_code == 202
    saved_again = client.post('/api/v1/acquisition/sessions/' + sid + '/save', headers=owner)
    assert saved_again.json()['id'] == saved.json()['id']
    task = wait_task(client, owner, saved.json()['id'])
    record = task['record']
    assert record['source'] == 'ads1292r_bluetooth'
    assert record['result']['acquisition']['continuity_verified'] is False
    assert len(record['result']['respiration_waveform']) == 40
    assert record['result']['respiration_sample_rate_hz'] == 500
    raw = client.get('/api/v1/records/' + record['id'] + '/raw', headers=owner)
    assert raw.status_code == 200
    assert 'resp_raw,ecg_raw' in raw.text
    manager.shutdown()
