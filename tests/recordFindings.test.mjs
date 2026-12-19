import {test} from 'node:test';
import assert from 'node:assert/strict';
import {recordFindings} from '../frontend/src/features/analyze/recordFindings.ts';

const result = {quality: {status:'ok'}, prediction: {status:'classified'}};
test('saved evidence only includes measured values', () => {
  const evidence = {measurements:{intervals_ms:{qrs_duration:92, qt:null}}, rate_analysis:{rr_mean_ms:810}};
  const rows = recordFindings({...result, prediction:{...result.prediction, evidence}});
  assert.deepEqual(rows.map(r => [r.name,r.value]), [['RR间期','810 ms'],['QRS波群','92 ms']]);
});
test('HGB merged class and zero counts', () => {
  const beat_analysis = {source:'edge_hgb', status:'classified', counts:{pvc:2,pac:0}};
  const rows = recordFindings({...result, beat_analysis});
  assert.equal(rows.length,1);
  assert.equal(rows[0].name,'VF 合并类');
  assert.equal(rows[0].localOnly,true);
});
test('four class label stays within the evaluated window', () => {
  const prediction = {...result.prediction,label:'afib', display_label:'房颤组',analysis_scope:{start_sec:5,end_sec:15}};
  const rows = recordFindings({...result, prediction, model_type:'openecg_fourclass'});
  assert.equal(rows[0].value,'5–15 秒 · 房颤组');
});
test('reject insufficient quality and missing evidence', () => {
  assert.deepEqual(recordFindings(result),[]);
  assert.deepEqual(recordFindings({...result,quality:{status:'insufficient'},rate_analysis:{average_bpm:90}}),[]);
});
test('rhythm and beat evidence can coexist', () => {
  const rhythm_analysis = {status:'classified',primary:'sinus',conduction_flags:['bbb']};
  const beat_analysis = {status:'classified',counts:{V:2,S:1}};
  assert.deepEqual(recordFindings({...result,rhythm_analysis,beat_analysis}).map(r=>r.name),
    ['窦性心律','束支传导阻滞','室性早搏','室上性早搏']);
});

import {beatMarker} from '../frontend/src/features/analyze/recordFindings.ts';
test('unclassified peaks have no label or alert', () => {
  for (const label of ['unknown', 'UNCLASSIFIED', 'untyped', 'Q', '']) {
    assert.deepEqual(beatMarker(label), {label:'',kind:'unknown'});
  }
  assert.equal(beatMarker('normal').kind, 'normal');
  assert.equal(beatMarker('pvc',true).label, 'VF');
  for (const label of ['pac','pvc','fusion','S','V','F']) assert.equal(beatMarker(label).kind,'attention');
});
