from types import SimpleNamespace
from threading import RLock

from hardware.acquisition import sample
from hardware.realtime import acquisition
from test_records_api import account, wait_task


def test_named_capture_to_history(client, monkeypatch, tmp_path):
    headers = account(client, 'monitor-archive')
    session = SimpleNamespace(lock=RLock(), task=None, directory=tmp_path,
                              signal=lambda: dict(sample(), model_type='all', source='ads1292r_bluetooth'))
    (tmp_path / 'samples.csv').write_text('mv\n0\n')
    monkeypatch.setattr(acquisition, 'get', lambda user, sid: session)
    path = '/api/v1/acquisition/sessions/mock/save'
    assert client.post(path, headers=headers, json={'title': 'x'*81}).status_code == 422
    saved = client.post(path, headers=headers, json={'title':'  早晨测量  '})
    assert saved.status_code == 202
    task = wait_task(client, headers, saved.json()['id'], timeout=45)
    assert task['status'] == 'completed'
    assert client.post(path, headers=headers).json()['id'] == saved.json()['id']
    item = client.get('/api/v1/records?page=1', headers=headers).json()['items'][0]
    assert (item['title'], item['source'], item['model_type']) == ('早晨测量', 'ads1292r_bluetooth', 'all')
    url = '/api/v1/records/' + item['id']
    assert client.get(url, headers=headers).json()['title'] == item['title']
    again = client.post(url + '/reanalyze', json={'model_type':'none'}, headers=headers)
    result = wait_task(client, headers, again.json()['id'], timeout=45)
    assert result['record']['title'] == '早晨测量（重分析）'
    assert client.get(url, headers=headers).json()['title'] == '早晨测量'
