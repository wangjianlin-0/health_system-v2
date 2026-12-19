import type { EcgResult } from '../../services/api';

export function beatMarker(label: string, mergedVf = false) {
  switch (label.trim().toUpperCase()) {
    case 'N': case 'NORMAL': case 'SINUS': return {label: 'N', kind: 'normal'} as const;
    case 'S': case 'PAC': return {label: 'S', kind: 'attention'} as const;
    case 'V': case 'VPC': case 'PVC': return {label: mergedVf ? 'VF' : 'V', kind: 'attention'} as const;
    case 'VF': return {label: 'VF', kind: 'attention'} as const;
    case 'F': case 'FUSION': return {label: 'F', kind: 'attention'} as const;
    case 'PACED': return {label: 'paced', kind: 'attention'} as const;
    default: return {label: '', kind: 'unknown'} as const;
  }
}

export type Finding = {name: string; value: string; meaning: string; localOnly?: boolean};

const rhythms = new Map([
  ['sinus', ['窦性心律', '模型认为这段节律符合窦房结发起心跳的特征。']],
  ['afib', ['心房颤动', '模型识别到与房颤相似的节律，需结合原始波形复核。']],
  ['avb', ['房室传导阻滞', '模型提示心房到心室的电信号传递可能受阻，不能据此判断分度。']],
  ['bbb', ['束支传导阻滞', '模型提示心室内的电信号传导可能延迟，需复核心电图。']],
  ['paced', ['起搏心律', '模型识别到与起搏相关的节律特征。']],
  ['ventricular', ['室性心律', '模型识别到可能起源于心室的节律特征。']],
]);

export function recordFindings(result: EcgResult): Finding[] {
  const p = result.prediction;
  const evidence = p.evidence;
  const measures = evidence?.measurements;
  const rhythm = evidence?.rhythm_analysis ?? result.rhythm_analysis;
  const beats = evidence?.beat_analysis ?? result.beat_analysis;
  if (result.quality.status === 'insufficient' || evidence?.quality?.status === 'insufficient'
      || p.status === 'skipped_quality') return [];
  const rows: Finding[] = [];
  const four = result.model_type === 'openecg_fourclass' || result.model_type === 'openecg_fourclass_cnn';
  const scope = p.analysis_scope;
  const window = four && scope?.start_sec != null && scope.end_sec != null
    ? `${scope.start_sec}–${scope.end_sec} 秒 · ` : '';
  const integrated = evidence?.integrated;
  const dimensions = integrated?.dimensions;
  const sources = dimensions && {...dimensions.rhythm, ...dimensions.conduction};
  const codes = sources ? Object.keys(sources) : !four && rhythm?.status === 'classified'
    ? [rhythm.primary, ...(rhythm.conduction_flags ?? [])]
    : p.status === 'classified' ? [p.label] : [];
  for (const code of new Set(codes)) {
    const entry = code && rhythms.get(code);
    const central = code && sources?.[code]?.includes('central');
    const scopeText = central && integrated?.central_window
      ? '中央窗口 ' + integrated.central_window.join('–') + ' 秒' : '';
    const origin = code && sources ? [sources[code]?.includes('standard') ? '全程滑窗' : '', scopeText].filter(Boolean).join(' · ') : '';
    if (entry) rows.push({name: entry[0], value: origin || window + (four && p.display_label
      ? p.display_label : `模型标签 ${code}`), meaning: entry[1]});
  }

  const saved = measures?.beats ?? p.beats;
  const counts = beats?.counts ?? saved?.by_type ?? {};
  const merged = beats?.source === 'edge_hgb' || /^hgb/i.test(beats?.model_version || p.model_version || '') || 'VF' in counts;
  function count(n: number, name: string, meaning: string, localOnly = false) {
    if (Number.isInteger(n) && n > 0) rows.push({name, value: `${n} 拍`, meaning, localOnly});
  }
  if (beats ? ['classified', 'fallback'].includes(beats.status) : p.status === 'classified') {
    const v = counts.pvc ?? counts.vpc ?? counts.VF ?? counts.V ?? saved?.vpc_count ?? 0;
    if (merged) count(v, 'VF 合并类', 'HGB 将 V、E、F 合并计数，不能据此区分具体类型。这里的 VF 不表示心室颤动。', true);
    else count(v, '室性早搏', '这些心拍被标记为室性早搏候选，计数来自逐拍分类。');
    count(counts.pac ?? counts.S, '室上性早搏', '这些心拍被标记为室上性提前心拍候选。');
    count(counts.fusion ?? counts.F, '融合心拍', '模型将这些心拍归入融合类，需结合波形确认。');
    count(counts.normal ?? counts.N, '正常类心拍', '这些心拍被归入正常类，不能据此判断整段心电正常。', true);
  }

  function measure(n: number | null | undefined, name: string, meaning: string, unit = 'ms') {
    if (typeof n === 'number' && Number.isFinite(n) && n > 0)
      rows.push({name, value: `${Number(n.toFixed(1))} ${unit}`, meaning});
  }
  const rate = evidence?.rate_analysis ?? result.rate_analysis;
  const peak = (evidence?.r_peak_analysis ?? result.r_peak_analysis)?.heart_rate;
  const heart = measures?.heart_rate ?? p.heart_rate;
  measure(rate?.average_bpm ?? heart?.bpm ?? peak?.bpm, '心率', '按每分钟折算的心跳次数。', '次/分');
  measure(rate?.rr_mean_ms ?? heart?.rr_mean_ms ?? peak?.rr_mean_ms, 'RR间期', '相邻两个 R 峰之间的平均时间。');
  const intervals = dimensions?.intervals_ms ?? measures?.intervals_ms ?? p.intervals_ms;
  measure(intervals?.p_duration, 'P波', '模型测得的 P 波时长中位数。');
  measure(intervals?.t_duration, 'T波', '模型测得的 T 波时长中位数。');
  measure(intervals?.qrs_duration, 'QRS波群', '本次测得的心室除极持续时间。');
  measure(intervals?.pr, 'PR间期', '从 P 波开始到 QRS 波群开始的时间。');
  measure(intervals?.qt, 'QT间期', '从 QRS 波群开始到 T 波结束的时间。');
  return rows;
}
