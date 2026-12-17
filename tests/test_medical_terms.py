import json
from unittest.mock import Mock

from app.services import medical_terms


def test_glossary(client, monkeypatch):
    transport = Mock()
    monkeypatch.setattr(medical_terms, 'HTTPSConnection', transport)
    monkeypatch.setenv('IQS_API_KEY', '')
    path = '/api/v1/ecg-terms/RR间期'
    assert client.post(path).status_code == 401
    body = {'username': 'reader', 'password': 'test-password-123'}
    client.post('/api/v1/auth/register', json=body)
    token = client.post('/api/v1/auth/login', json=body).json()['token']
    client.headers.update({'Authorization': 'Bearer ' + token})
    assert 'error' in client.post(path).json()
    monkeypatch.setenv('IQS_API_KEY', 'mock')
    assert client.post('/api/v1/ecg-terms/自由文本').status_code == 400
    transport.assert_not_called()
    response = transport.return_value.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"messages":[]}'
    assert 'error' in client.post(path).json()
    response.read.return_value = json.dumps({'messages': [{'content': '说明[1]', 'metaData': {
        'raDocList': [{'title': '参考书', 'rawUrl': ''}]}}]})
    answer = client.post(path).json()
    assert answer['cached'] is False
    assert answer['sources'][0]['title'] == '参考书'
    method, url, payload, headers = transport.return_value.request.call_args.args
    assert (method, url) == ('POST', '/medical/answer')
    assert headers['Authorization'] == 'Bearer mock'
    assert 'RR间期' in json.loads(payload)['query']
    assert client.post(path).json() == {**answer, 'cached': True}
    assert transport.call_count == 2
