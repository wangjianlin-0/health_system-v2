"""On-demand CleverSee glossary. Only public term names leave the device."""
import json
import os
from http.client import HTTPSConnection, HTTPException
from threading import Lock

from ai_model.explanation.generator import _load_project_env
from app.services.storage import connect

_locks = {term: Lock() for term in (
    '心率', '室上性早搏', '融合心拍', '束支传导阻滞', '起搏心律', '室性心律',
    '室性早搏', '房性早搏', '心房颤动', '房室传导阻滞', '窦性心律',
    'RR间期', 'QRS波群', 'PR间期', 'QT间期', 'ST段', 'P波', 'T波',
)}


def _query(term, key):
    conn = HTTPSConnection('cloud-iqs.aliyuncs.com', timeout=8)
    try:
        conn.request('POST', '/medical/answer',
                     json.dumps({'query': f'心电图中的{term}是什么意思？请通俗解释'}),
                     {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
        response = conn.getresponse()
        if response.status != 200:
            return {'error': f'医疗问答请求失败（HTTP {response.status}），请检查服务权限和配额。'}
        data = json.loads(response.read())
    finally:
        conn.close()
    for msg in data.get('messages') or []:
        content = msg.get('content')
        if not isinstance(content, str) or not content.strip():
            continue
        docs = (msg.get('metaData') or {}).get('raDocList') or []
        sources = []
        for i, doc in enumerate(docs, 1):
            if isinstance(doc, dict) and isinstance(doc.get('title'), str):
                url = doc.get('rawUrl')
                sources.append({'index': i, 'title': doc['title'],
                                'url': url if isinstance(url, str) and url.startswith(('https://', 'http://')) else ''})
        return {'content': content.strip(), 'sources': sources}
    return {'error': '暂未查到该术语的解释。'}


def explain(term):
    if term not in _locks:
        raise ValueError('不支持该术语')
    with _locks[term]:
        with connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS medical_terms (term TEXT PRIMARY KEY, answer TEXT NOT NULL)')
            row = db.execute('SELECT answer FROM medical_terms WHERE term=?', (term,)).fetchone()
        if row:
            return {**json.loads(row[0]), 'cached': True}
        _load_project_env()
        key = os.getenv('IQS_API_KEY', '').strip()
        if not key:
            return {'error': '尚未配置医疗问答服务，请在后端设置 IQS_API_KEY。'}
        try:
            answer = _query(term, key)
        except (OSError, HTTPException, ValueError, TypeError, AttributeError):
            return {'error': '医疗问答服务暂时不可用，请稍后重试。'}
        if 'error' in answer:
            return answer
        with connect() as db:
            db.execute('INSERT OR REPLACE INTO medical_terms VALUES (?, ?)', (term, json.dumps(answer)))
        return {**answer, 'cached': False}
