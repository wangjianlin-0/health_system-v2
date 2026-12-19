// 共享请求适配；各业务页面由对应负责人维护。
export interface QualityInfo {
  status: string;
  reasons: string[];
  scope: string;
  score?: number | null;
  grade?: string | null;
  warnings?: string[];
  reason_codes?: string[];
  version?: string;
  metrics?: {
    baseline_wander?: {ratio: number | null; level: string};
    powerline_interference?: {frequency_hz: number | null; ratio: number | null; level: string};
    motion_artifact?: {outlier_fraction: number | null; level: string};
    flatline?: {fraction: number; level: string};
    lead_off?: {suspected: boolean; evidence: string[]};
    status_frame?: {available: boolean; count: number; abnormal_count: number; abnormal_fraction: number};
    snr?: {db: number | null; level: string};
    bsqi?: {score: number | null; level: string; matched: number; detector_a: number; detector_b: number;
      window_seconds: number; windows: Array<{start_sec: number; end_sec: number; score: number}>};
  };
  guidance?: string[];
}
export interface HeartRate {
  bpm: number;
  min_bpm?: number;
  max_bpm?: number;
  rr_mean_ms?: number | null;
  rr_cv?: number;
  regularity?: string | null;
}
export interface IntegratedEvidence {
  dimensions: {
    rhythm: Record<string, string[]>;
    conduction: Record<string, string[]>;
    intervals_ms: Record<string, number>;
    beats: {counts: Record<string, number>; review_status?: string};
    rate: {average_bpm?: number; rr_mean_ms?: number};
    respiration: {rate_bpm?: number; cycle_count?: number};
    quality: {score?: number};
  };
  central_window?: number[] | null;
  central_status?: string;
  central_source?: string | null;
  standard_status?: string;
  conflicts: {dimension: string; count?: number; window?: number[]; standard?: string; central?: string}[];
}

export interface Prediction {
  joint_analysis?: {
    central_fourclass?: {status: string; display_label?: string; analysis_scope?: {start_sec: number; end_sec: number}};
    beat_review: {status: string; cnn_status: string; agree_count: number; disagree_count: number; unmatched_primary: number};
  };
  intervals_ms?: Partial<Record<'qrs_duration' | 'pr' | 'qt' | 'p_duration' | 't_duration', number | null>> | null;
  evidence?: {
    integrated?: IntegratedEvidence;
    measurements?: Pick<Prediction, 'heart_rate' | 'beats' | 'intervals_ms'>;
    rhythm_analysis?: RhythmAnalysis;
    beat_analysis?: BeatAnalysis;
    rate_analysis?: RateAnalysis;
    r_peak_analysis?: RPeakAnalysis;
    quality?: QualityInfo;
  };
  classes?: string[];
  preview?: boolean;
  inference_ms?: number;
  status: string;
  label: string | null;
  display_label?: string;
  confidence: number | null;
  analysis_scope?: {start_sec?: number; end_sec?: number};
  model_version?: string | null;
  explanation: string;
  heart_rate?: HeartRate | null;
  beat_model?: {requested: string; status?: string; model_version?: string | null};
  rhythm_model?: {status?: string; model_version?: string | null; analysis_scope?: unknown};
  beats?: {count: number; vpc_count?: number; classified_count?: number; unclassified_count?: number;
    by_type?: Record<string, number>; items?: BeatItem[]} | null;
  explanation_detail?: {
    model?: string;
    status?: string;
    summary?: string;
    elderly_summary?: string;
    family_sections?: Array<{key: string; title: string; text: string}>;
    professional_interpretation?: string;
    condition_education?: Array<{condition: string; what_it_means: string; possible_symptoms: string[];
      common_associations: string[]; when_to_seek_care: string[]; not_patient_facts: boolean}>;
    evidence?: string[];
    uncertainty?: string[];
    reassurance?: string;
    next_steps?: string[];
    risk_level?: string;
    provider?: string;
  } | null;
}
export interface BeatEvent {
  sample?: number | null; time_sec?: number | null; label: string; raw_label?: string | null;
  confidence?: number | null; source?: string;
}
export interface BeatAnalysis {
  status: string; source: string; model_version?: string | null; fallback_reason?: string | null;
  total: number; counts: Record<string, number>; events: BeatEvent[]; limitations?: string[];
}
export interface RPeakAnalysis {
  status: string; provider: string; reason?: string | null; fallback_reason?: string; count: number;
  events: Array<{sample: number; time_sec: number; type: string; source: string}>;
  heart_rate?: HeartRate & {source?: string}; scope: string;
}
export interface RhythmAnalysis {
  status: string; primary: string; raw_label: string; confidence?: number | null;
  distribution?: Record<string, number>; conduction_flags: string[];
  ventricular_rhythm: boolean; paced_rhythm: boolean; model_version?: string | null;
}
export interface RateAnalysis {
  result: 'low' | 'in_range' | 'high' | 'unknown'; average_bpm?: number | null;
  min_bpm?: number | null; max_bpm?: number | null; rr_mean_ms?: number | null;
  rr_cv?: number | null; regularity?: string | null;
  display_thresholds: {low_bpm: number; high_bpm: number}; scope: string;
}
export interface RespirationAnalysis {
  available?: boolean; status?: string; provider: string; rate_bpm?: number | null;
  regularity?: string | null; cycle_count?: number; pause_candidates: Array<{
    start_sec: number; end_sec: number; duration_sec: number; threshold_sec: number; label: string;
  }>; calibrated_ohm: boolean; scope?: string; fallback_reason?: string;
}
export interface SafetyResult {
  level: 'urgent_symptoms' | 'repeat_measurement' | 'needs_review' | 'reference_only';
  urgent: boolean; reasons: string[]; message: string; source: 'fixed_rules';
}
export interface BeatItem {
  beat_id: number; r_sample500: number; r_seconds: number; waveform_ready_sample500: number;
  decision_sample500?: number; valid: boolean; label: string; class_id: number;
  confidence: number | null; probabilities: number[] | null;
}
export interface EcgResult {
  source: string;
  model_type?: string;
  waveform: number[];
  waveform_processed_mV?: number[];
  sample_rate_hz: number;
  unit: string;
  duration_sec: number;
  lead?: string | null;
  quality: QualityInfo;
  prediction: Prediction;
  beat_analysis?: BeatAnalysis;
  r_peak_analysis?: RPeakAnalysis;
  rhythm_analysis?: RhythmAnalysis;
  rate_analysis?: RateAnalysis;
  respiration_analysis?: RespirationAnalysis;
  safety?: SafetyResult;
  mode?: string;
  processing_version?: string;
  heart_rate_bpm?: number | null;
}
export interface WaveformPoint {t: number; v: number;}
export interface WaveformWindow {
  record_id: string;
  sample_rate_hz: number;
  unit: string;
  total_samples: number;
  start_sec: number;
  end_sec: number;
  returned_points: number;
  mode: string;
  points: WaveformPoint[];
}
export interface RecordSummary {
  title?: string;
  model_type?: string;
  id: string;
  created_at: string;
  updated_at: string;
  task_id: string | null;
  source: string | null;
  lead: string | null;
  unit: string | null;
  sample_rate_hz: number | null;
  duration_sec: number | null;
  n_samples: number | null;
  quality_status: string | null;
  quality_score: number | null;
  label: string | null;
  confidence: number | null;
  heart_rate_bpm: number | null;
  model_version: string | null;
  processing_version: string | null;
  note: string | null;
  supersedes_record_id: string | null;
  owner_username?: string | null;
}
export interface RecordDetail extends RecordSummary {
  body_context?: {scene: string | null; feeling: string | null};
  task_status: string;
  result: EcgResult;
  owned?: boolean;
  has_raw_file?: boolean;
}
export type RecordResult = RecordDetail;
export interface RecordPage {items: RecordSummary[]; page: number; page_size: number; total: number; pages: number; shared: boolean;}
export interface RecordTrendPoint {
  date: string;
  records: number;
  quality: Record<string, number>;
  classified: number;
  heart_rate_bpm: number | null;
  heart_rate_min_bpm: number | null;
  heart_rate_max_bpm: number | null;
}
export interface TrendSummary {
  total: number;
  classified: number;
  insufficient: number;
  heart_rate_days: number;
  avg_heart_rate_bpm: number | null;
  last_record_at: string | null;
}
export interface RecordTrends {
  days: RecordTrendPoint[];
  days_requested: number;
  timezone: string;
  shared: boolean;
  summary: TrendSummary;
}
export type TaskStatus = 'pending' | 'running' | 'completed' | 'failed' | 'cancelled';
export interface AnalysisTask {
  id: string;
  status: TaskStatus;
  stage: string | null;
  outcome: string | null;
  error: string | null;
  error_code: string | null;
  record_id: string | null;
  source: string | null;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
  cancel_requested: boolean;
  processing_version: string;
  source_record_id: string | null;
  duration_ms: number | null;
  record?: RecordDetail | null;
}
export interface TaskPage {items: AnalysisTask[]; page: number; page_size: number; total: number; pages: number;}
export interface Grant {
  id: string; username: string; active: number;
  status: 'pending' | 'accepted' | 'declined' | 'revoked' | 'expired';
  created_at: number; expires_at: number | null;
}
export interface Notification {id: string; message: string; status: string;}

export class ApiError extends Error {
  status: number;
  code: string;
  requestId?: string;

  constructor(message: string, status: number, code = 'request_failed', requestId?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

const base = '/api/v1';

function authHeaders(): Headers {
  const headers = new Headers();
  const token = sessionStorage.getItem('ecg_token');
  if (token) headers.set('Authorization', `Bearer ${token}`);
  return headers;
}

function handleUnauthorized(status: number) {
  if (status === 401) {
    sessionStorage.removeItem('ecg_token');
    window.dispatchEvent(new Event('ecg:logout'));
  }
}

function errorFrom(data: unknown, status: number, requestId?: string): ApiError {
  const body = data as {detail?: unknown; code?: unknown} | null;
  const message = typeof body?.detail === 'string' ? body.detail : `请求失败 (${status})`;
  const code = typeof body?.code === 'string' ? body.code : 'request_failed';
  return new ApiError(message, status, code, requestId);
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  const token = sessionStorage.getItem('ecg_token');
  if (token) headers.set('Authorization', `Bearer ${token}`);
  if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json');
  const response = await fetch(base + path, {...options, headers});
  const text = await response.text();
  let data: unknown = null;
  if (text) {
    try {data = JSON.parse(text);} catch {data = null;}
  }
  if (!response.ok) {
    handleUnauthorized(response.status);
    throw errorFrom(data, response.status, response.headers.get('X-Request-ID') ?? undefined);
  }
  return data as T;
}

export function post<T>(path: string, body: unknown = {}) {
  return request<T>(path, {method: 'POST', body: JSON.stringify(body)});
}

export function uploadWithProgress<T>(path: string, body: FormData,
  onProgress?: (percent: number) => void): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', base + path);
    const token = sessionStorage.getItem('ecg_token');
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`);
    xhr.upload.onprogress = event => {
      if (event.lengthComputable && onProgress) onProgress(Math.round(event.loaded / event.total * 100));
    };
    xhr.onerror = () => reject(new ApiError('网络错误，请检查连接', 0, 'network_error'));
    xhr.onload = () => {
      let data: unknown = null;
      try {data = xhr.responseText ? JSON.parse(xhr.responseText) : null;} catch {data = null;}
      if (xhr.status >= 200 && xhr.status < 300) return resolve(data as T);
      handleUnauthorized(xhr.status);
      reject(errorFrom(data, xhr.status));
    };
    xhr.send(body);
  });
}

export async function downloadFile(path: string, filename: string): Promise<void> {
  const response = await fetch(base + path, {headers: authHeaders()});
  if (!response.ok) {
    let data: unknown = null;
    try {data = await response.json();} catch {data = null;}
    handleUnauthorized(response.status);
    throw errorFrom(data, response.status);
  }
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function localTimezone(): string {
  try {return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';} catch {return 'UTC';}
}

export function qualityLabel(status: string | null): string {
  if (status === 'basic_checks_passed') return '基础检查通过';
  if (status === 'insufficient') return '信号质量不足';
  if (!status) return '质量未知';
  return status;
}

export function outcomeLabel(outcome: string | null): string {
  if (outcome === 'classified') return '已分类';
  if (outcome === 'skipped_quality') return '质量不足，未分类';
  if (outcome === 'model_unavailable') return '未接入模型';
  if (outcome === 'unknown') return '结果未知';
  return outcome || '—';
}

export function recordSourceLabel(source: string | null): string {
  const labels: Record<string, string> = {csv_export: 'CSV 导入', csv_upload: 'CSV 导入', synthetic_replay: '示例回放', live_capture: '实时测量', ads1292r_bluetooth: '实时测量', ads1292r_csv: 'CSV 导入'};
  return source ? labels[source] ?? '心电测量' : '心电测量';
}

export function modelDisplay(version?: string | null, requested?: string | null): string {
  if (requested === 'all') return '智能联合分析';
  if (requested === 'openecg_fourclass_cnn') return 'OpenECG 四分类 + CNN';
  if (requested === 'openecg_fourclass') return 'OpenECG 四分类';
  if (requested === 'none') return '仅信号检查';
  const value = (version || requested || '').toLowerCase();
  if (requested === 'ensemble' || value.includes('ensemble') || value.includes('primary+hgb')) return 'CNN + HGB 复核';
  if (value.includes('openecg')) return 'OpenECG';
  if (value.includes('hgb')) return 'HGB v92';
  if (value.includes('cnn')) return 'CNN H27';
  if (value === 'none' || value.includes('signal')) return '仅信号检查';
  return '未获得模型结果';
}
