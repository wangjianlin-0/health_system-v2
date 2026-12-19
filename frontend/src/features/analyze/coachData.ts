import type { QualityInfo } from '../../services/api';

const levels: Record<string, string> = {
  low: '低', moderate: '中等', high: '高', good: '良好', fair: '一般', poor: '偏低',
};
const reasons: Record<string, string> = {
  record_too_short: '记录时长过短', empty_signal: '没有有效信号',
  flatline: '较长时间没有波形变化', lead_off_suspected: '疑似接触不良',
  status_frame_abnormal: '设备状态异常', rpeak_detection_unreliable: '心拍定位不一致',
};
function percent(value: number | null | undefined) {
  return value == null ? null : (value * 100).toFixed(1) + '%';
}

export function coachData(q: QualityInfo) {
  const m = q.metrics ?? {};
  const {baseline_wander: base, powerline_interference: line, motion_artifact: motion,
    flatline: flat, lead_off: lead, snr, bsqi, status_frame: device} = m;
  const rows: {name: string; value: string; caption: string; attention: boolean}[] = [];
  const tips = new Set<string>();
  function add(name: string, value: string | null, caption: string, issue: boolean, tip: string) {
    rows.push({name, value: value ?? '未提供', caption, attention: issue});
    if (issue) tips.add(tip);
  }
  const codes = q.reason_codes ?? [];
  if (codes.includes('record_too_short')) tips.add('延长连续录制时间，等采集完成后再停止。');
  if (codes.includes('empty_signal')) tips.add('检查采集通道是否有数据，再重新录制。');
  add('基线漂移', percent(base?.ratio), '低频幅度比 · ' + (levels[base?.level ?? ''] ?? '未知'),
    base?.level === 'high', '波形基线起伏明显。请放松手臂、保持身体稳定，并检查电极是否贴紧。');
  add('工频干扰', percent(line?.ratio), (line?.frequency_hz ? line.frequency_hz + ' Hz ' : '') +
    '功率比 · ' + (levels[line?.level ?? ''] ?? '未知'), line?.level === 'high',
    '工频成分较强，可能与周围电器有关。请远离充电器和电源线后复测。');
  add('运动伪差', percent(motion?.outlier_fraction), '突变点占比 · ' + (levels[motion?.level ?? ''] ?? '未知'),
    motion?.level === 'high', '波形突变较多。请固定导线，采集时尽量避免移动或拉扯。');
  add('平直片段', percent(flat?.fraction), '波形几乎不变的窗口占比', (flat?.fraction ?? 0) >= .2,
    '部分片段缺少波形变化。检查导线和采集通道，确认波形恢复后重新录制。');
  const short = lead?.evidence?.includes('empty_or_too_short');
  add('电极接触', !lead || short ? null : lead.suspected ? '疑似异常' : '未提示异常',
    short ? '数据不足，无法判断' : '根据波形间接判断', !!lead?.suspected && !short,
    '波形提示可能接触不良。检查电极贴合和导线插头，避免松动。');
  add('信噪比 SNR', snr?.db == null ? null : snr.db.toFixed(1) + ' dB',
    '信号与噪声之比 · ' + (levels[snr?.level ?? ''] ?? '未知'), snr?.level === 'poor',
    '噪声可能掩盖波形细节。请检查接触情况，换到电气干扰较少的位置复测。');
  add('心拍一致性 bSQI', percent(bsqi?.score), '两种心拍定位方法的吻合度',
    bsqi?.score != null && bsqi.score < .8, '两种方法对心拍位置判断有差异，请对照原始波形复核，必要时重新测量。');
  add('设备状态帧', device?.available ? device.abnormal_count + ' / ' + device.count : '未采集',
    device?.available ? '异常帧数 / 总帧数' : '没有硬件状态数据', !!device?.available && device.abnormal_count > 0,
    '设备报告了异常状态。检查采集设备和连接，待状态恢复后重新测量。');
  const problems = [...new Set([...(q.reasons?.length ? q.reasons : codes.map(c => reasons[c] ?? c)), ...(q.warnings ?? [])])];
  if (base?.level === 'high') problems.push('基线缓慢上下移动，可能与姿势变化或电极接触不稳有关。');
  if (motion?.level === 'high') problems.push('波形中有较多突然变化的点，移动、导线牵拉都可能产生类似现象。');
  if (line?.level === 'high') problems.push('电源频率附近的信号较强，附近的用电设备可能引入干扰。');
  if (lead?.suspected && !short) problems.push('接触异常是根据波形特征推测的，需检查电极和导线才能确认。');
  if (!problems.length && q.metrics && rows.some(row => row.attention))
    problems.push('标为“关注”的指标可能影响波形识别，仅凭当前记录无法确定具体原因。');
  for (const tip of q.guidance ?? []) {
    if (base?.level === 'high' && tip.includes('低频基线')) continue;
    if (line?.level === 'high' && tip.includes('充电器')) continue;
    tips.add(tip);
  }
  if (!tips.size) tips.add(q.status === 'insufficient' ? '请检查设备连接并重新测量。' :
    q.metrics ? '下次测量时保持相近的姿势和采集环境，便于对比。' : '请重新分析此记录以获取完整质量指标。');
  return {rows, problems, tips: [...tips]};
}
