import {test} from 'node:test';
import assert from 'node:assert/strict';
import {coachData} from './src/features/analyze/coachData.ts';

test('renders eight metrics, preserves zero and flags drift on passed records', () => {
  const data = coachData({status:'basic_checks_passed',metrics:{
    baseline_wander:{level:'high',ratio:.42},flatline:{fraction:0},bsqi:{score:.95},
    status_frame:{available:false},snr:{db:11.2,level:'fair'},
  }});
  assert.equal(data.rows.length,8);
  assert.equal(data.rows.filter(r=>r.attention).length,1);
  assert.equal(data.rows[3].value,'0.0%');
  assert.equal(data.rows[7].value,'未采集');
  assert.ok(data.tips.some(t=>t.includes('基线')));
});
test('retains failure reasons, warnings and all guidance', () => {
  const data=coachData({status:'insufficient',reason_codes:['record_too_short'],
    warnings:['局部平直'],guidance:['检查连接','重新测量'],metrics:{bsqi:{score:0}}});
  assert.deepEqual(data.problems,['记录时长过短','局部平直']);
  assert.ok(data.tips.includes('重新测量'));
  assert.equal(data.rows[6].attention,true);
});
test('missing legacy metrics are not treated as normal',()=>{
  assert.ok(coachData({status:'unknown'}).rows.every(r=>['未采集','未提供'].includes(r.value)));
});
