import {useEffect, useState} from 'react';
import {post, type QualityInfo} from '../../services/api';
import {coachData} from './coachData';
import './QualityCoach.css';

type Reply = {summary?: string; error?: string; retry?: boolean};
const pending = new Map<string, Promise<Reply>>();
function loadCoach(id: string) {
  const current = pending.get(id);
  if (current) return current;
  const task = post<Reply>('/records/' + encodeURIComponent(id) + '/quality-coach')
    .catch(() => ({error: '暂时无法获取在线解读，请检查网络或重启后端。', retry: true}))
    .finally(() => pending.delete(id));
  pending.set(id, task);
  return task;
}

export default function QualityCoach({quality, id, close}: {quality: QualityInfo; id: string; close: () => void}) {
  const {rows, problems, tips} = coachData(quality);
  const [reply, setReply] = useState<Reply>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    loadCoach(id).then(data => { if (active) setReply(data); });
    return () => { active = false; };
  }, [id, attempt]);
  return <section id="quality-coach" className="quality-coach" aria-label="质量教练">
    <header><h2>质量教练</h2><button type="button" onClick={close}>收起 ↑</button></header>
    <div className="coach-summary" aria-live="polite">
      <b>DeepSeek · 采集质量解读</b>
      <p>{reply?.summary || reply?.error || '正在根据本次信号指标生成解读…'}</p>
      {reply?.retry && <button type="button" onClick={() => {setReply(undefined); setAttempt(n => n + 1);}}>重新获取</button>}
    </div>
    <div className="coach-metrics">{rows.map(row =>
      <div key={row.name} className={row.attention ? 'coach-attention' : ''}>
        <span>{row.name}{row.attention && <em>关注</em>}</span>
        <strong>{row.value}</strong><small>{row.caption}</small>
      </div>)}</div>
    <div className="coach-notes">
      <div><h3>问题与可能原因</h3>
        {problems.length ? <ul>{problems.map(p => <li key={p}>{p}</li>)}</ul> :
          <p>{quality.status === 'insufficient' ? '本次信号未通过检查，未返回具体原因。' : '本次记录没有额外的质量提示。'}</p>}
      </div>
      <div><h3>怎样改善采集</h3><ul>{tips.map(t => <li key={t}>{t}</li>)}</ul></div>
    </div>
    <small>这里评估的是信号的录制质量，不能用于判断心脏健康状况。</small>
  </section>;
}
