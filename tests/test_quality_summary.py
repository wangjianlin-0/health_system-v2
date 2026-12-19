from app.services import quality_coach as coach


def test_quality_summary_is_aggregate_only_and_cached(monkeypatch):
    monkeypatch.setenv('ECG_EXPLANATION_PROVIDER', 'deepseek')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'mock')
    calls = []

    def fake(prompt, data, **kwargs):
        calls.append(data)
        return {'summary': '请保持稳定。'}, 'deepseek', 'test'

    monkeypatch.setattr(coach, 'request_json', fake)
    coach._summarize.cache_clear()
    sample = {'status': 'basic_checks_passed', 'note': 'private', 'metrics': {
        'bsqi': {'score': 0.93, 'windows': ['private']},
        'status_frame': {'available': False}, 'waveform': ['private']}}
    assert coach.explain_quality(sample)['summary'] == '请保持稳定。'
    assert coach.explain_quality(sample)['summary'] == '请保持稳定。'
    assert calls == [{'status': 'basic_checks_passed', 'reason_codes': [], 'bsqi': {'score': 0.93}}]
    coach._summarize.cache_clear()


def test_quality_endpoint_permissions(client, monkeypatch):
    path = '/api/v1/records/unknown/quality-coach'
    assert client.post(path).status_code == 401
    body = {'username': 'quality-user', 'password': 'test-password-123'}
    client.post('/api/v1/auth/register', json=body)
    token = client.post('/api/v1/auth/login', json=body).json()['token']
    client.headers.update({'Authorization': 'Bearer ' + token})
    assert client.post(path).status_code == 404
    from app.services import records
    monkeypatch.setattr(records, 'detail', lambda user, identifier: {'result': {'quality': {}}})
    assert 'error' in client.post(path).json()
