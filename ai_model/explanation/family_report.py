"""Guard the free-form family explanation with record-specific facts."""
import json
import re

TITLES = {
    'rate': '心跳快慢和节奏怎么样？', 'beats': '哪些心跳值得留意？',
    'rhythm': '心跳主要从哪里发起？', 'conduction': '心脏里的电信号传得怎么样？',
    'intervals_ms': '心电图上的时间代表什么？', 'respiration': '呼吸情况怎么样？',
    'quality': '这次测量能说明多少？',
}

PROMPT = """
在上述 JSON 对象中额外增加 family_sections 对象，以下七个键全部必填，每个值是您为这次记录
新写的一段自然中文，不是列表。像坐在家人身边一起看报告，用“您”、短句、日常用词。
先说观察到了什么，再说对日常生活意味着什么、哪些还不能判断。每项约两三句话，不重复摘要。
elderly_summary 先说最值得留意的发现和一件可做的事，不机械罗列数字。professional_interpretation
只补充局限。不要用“放心”“不紧急”“没有急救信号”等话判断安全，urgent=false 只表示未触发规则。
不得代入未提供的年龄、静息状态或症状。可以说“有些人可能会……”，并说明是否出现需本人确认。
有异常时说明值得复核的原因，建议保存原图、记录当时感受和咨询医生。不要给诊断或治疗方案。
family_sections 各键说明如下，输入都在 dimensions 中。没有数据只说明未取得该项结果，不能推测。
rate：平均及最低最高心率、规律性，RR 是相邻两次心跳之间的时间。
beats：总数与分类；normal正常类，pac室上性异位类，pvc室性异位类，fusion融合类，unknown未分类。
用“模型标记”“疑似”，只使用“室上性异位类”，全文禁止出现“房早”“房性早搏”。未分类不计入异常。
conflicts 里的 beats.count 是同一批心拍中 CNN 和 HGB 分类意见不同的拍数，已经包含在总数中。
绝不能说成漏算、数量差异、计数冲突或新增异常。若有分歧请在 beats 明确说明两种模型判断不同，直接写“这些心拍已计入总数”。
rhythm：用日常语言说明节律提示和逐拍提示为何可以同时出现。
conduction：avb 是房室传导筛查提示，bbb 是束支传导筛查提示，解释电信号而非血管。
结合来源说清全程滑窗与中央窗口，不能合并为确诊。中央窗口结论不可推广至整段。
intervals_ms：逐一解释有数据的 PR、QRS、QT、P 波和 T 波，用毫秒，不自行推算 QTc 或套用阈值。每个数值后用括号解释对应过程，不能只列数字。
respiration：区分每分钟呼吸率和记录内的周期数，不推断血氧或肺功能。
quality：解释质量分数只表示信号可分析程度，不是准确率。不要虚构噪声、运动或电极问题。
数字请直接引用原值，不另加参考范围。evidence 最多三条的限制不适用于 family_sections。
"""


def validate_family(answer, data):
    parts = answer.get('family_sections')
    if not isinstance(parts, dict) or set(parts) != set(TITLES):
        raise ValueError('incomplete_family_sections')
    if any(not isinstance(v, str) or not v.strip() for v in parts.values()):
        raise ValueError('empty_family_section')
    text = json.dumps(answer, ensure_ascii=False)
    text = re.sub(r'(?:不是|并非|不表示|不代表|不等于|不能确定为|不能认定为|不能直接认定为|没有)(?:出现了?|存在)?(?:漏算|漏计|计数冲突|房性早搏|房早)', '', text)
    if re.search(r'不算紧急|并不紧急|没有(?:看到|发现)?(?:需要立即)?急救|无需就医|可以放心|房性早搏|房早', text):
        raise ValueError('unsupported_claim')
    dimensions = data['dimensions']
    parts = dict(parts)
    corrected = set()
    if dimensions['intervals_ms'] and not any(x in parts['intervals_ms'] for x in ('心房','心室','恢复')):
        corrected.add('intervals_ms')
    beats = dimensions['beats']
    counts = beats.get('counts') or {}
    if counts and sum(counts.values()) == beats.get('total'):
        if re.search(r'漏算|漏计|计数冲突|合计.{0,12}(?:不符|差异)|总数.{0,10}(?:不一致|差异)', text):
            raise ValueError('incorrect_count_claim')
    for conflict in data.get('conflicts', []):
        if conflict['dimension'] == 'beats' and conflict.get('count'):
            if not re.search(r'分歧|不一致|不同|不一样|不相同', parts['beats']):
                raise ValueError('missing_review')
    for key, sentence in parts.items():
        values = list(dimensions[key].values())
        if key == 'beats':
            values += list(counts.values()) + [c.get('count') for c in data.get('conflicts', []) if c['dimension'] == 'beats']
        if key in ('rhythm', 'conduction', 'intervals_ms'):
            values += [10, *(data.get('central_window') or [])]
        if key == 'quality':
            values.append(100)
        allowed = {float(n) for n in values if type(n) in (float, int)}
        for n in re.findall(r'(?<![A-Za-z\d])\d+(?:\.\d+)?(?=\s*(?:次|拍|毫秒|分|秒|个周期))', sentence):
            if float(n) not in allowed:
                corrected.add(key)
        if not dimensions[key] and not re.search(r'无|没|未|缺|不足|不能|不够', sentence):
            corrected.add(key)
    fallback = {row['key']: row for row in local_sections(data)} if corrected else {}
    return [{**fallback[k], 'local': True} if k in corrected else
            {'key': k, 'title': title, 'text': parts[k].strip()} for k, title in TITLES.items()]

GLOSS = {
    'rate': ['心率表示每分钟大约跳多少次，RR 是相邻两次心跳之间的时间。',
             '即使心跳间隔相对规律，也可能有个别心拍的形状与其他心拍不同。'],
    'beats': ['逐拍分类看的是每次心跳的波形，不能仅凭类别确定病因。',
              '正常类只表示该拍符合模型的这一类特征，不能据此判断整段心电。'],
    'rhythm': ['心律描述心跳由哪里发起、怎样排列，与单个心拍的形状是不同的信息。',
               '短时间内看到的节律未必代表全天情况。'],
    'conduction': ['传导说的是心脏内部电信号的传递过程，单导联筛查不能确定具体类型。',
                   '心跳的起点和电信号传递的路径是两回事，心律和传导提示可以同时出现。'],
    'intervals_ms': ['这些时间来自代表性片段，不能单凭某个数值作出诊断。',
                     '这些时间是模型从波形上估算的，需结合原始心电图判断。'],
    'respiration': ['呼吸率是折算到每分钟的次数，周期数是这段记录中实际识别到的次数。',
                    '呼吸数据只反映本次采集时段，不能代表全天。'],
    'quality': ['评分反映信号是否便于分析，不能用来判断心脏健康程度。',
                '信号质量与分类准确率是不同的指标，质量分数不代表诊断把握。'],
}
LABELS = {'sinus': '窦性心律特征（心跳看起来从通常的起点发出）',
          'afib': '房颤样特征（心房电活动可能不规则）', 'afl': '房扑样特征',
          'paced': '起搏相关特征', 'ventricular': '室性心律特征', 'other': '其他心律特征',
          'avb': '房室传导阻滞组（心房到心室的电信号传递可能受阻）',
          'bbb': '束支传导阻滞组（电信号沿心室内的分支传递时可能延迟）'}
BEATS = {'normal': '正常类', 'pac': '室上性异位类（可能来自心室上方）',
         'pvc': '室性异位类（可能来自心室）', 'fusion': '融合类', 'paced': '起搏类',
         'VF': '室性与融合合并类', 'unknown': '未分类'}
TIMES = {'pr': 'PR（从心房开始激动到心室开始激动）', 'qrs_duration': 'QRS（心室电激动）',
         'qt': 'QT（心室电激动到恢复）', 'p_duration': 'P 波（心房电激动）',
         't_duration': 'T 波（心室恢复相关波形）'}

def _facts(data):
    d = data['dimensions']
    rows = {key: [] for key in TITLES}
    def value(key, name, title, unit):
        n = d[key].get(name)
        if isinstance(n, (int, float)):
            rows[key].append(f'{title} {n:g} {unit}')

    value('rate', 'average_bpm', '平均心率', '次/分')
    value('rate', 'min_bpm', '最低', '次/分')
    value('rate', 'max_bpm', '最高', '次/分')
    value('rate', 'rr_mean_ms', '平均 RR 间期', '毫秒')
    regular = d['rate'].get('regularity')
    if regular in ('regular', 'irregular'):
        rows['rate'].append('心跳间隔相对规律' if regular == 'regular' else '心跳间隔不规则')
    b = d['beats']
    counts = b.get('counts') or {}
    total = b.get('total')
    mismatch = bool(counts and total is not None and sum(counts.values()) != total)
    if total or counts and any(counts.values()):
        if total:
            rows['beats'].append(f'共定位 {total} 拍')
        rows['beats'].extend(f'{name} {counts[k]} 拍' for k, name in BEATS.items() if counts.get(k))
        if counts.get('unknown'):
            rows['beats'].append('未分类只表示未能判断该拍类型')
        if mismatch:
            rows['beats'].append('原始分类合计与总数不符，请核对原始记录')
    if b.get('review_status') in ('model_unavailable', 'no_valid_beats'):
        rows['beats'].append('本次未取得可用的 HGB 复核结果')
    span = data.get('central_window')
    for key in ('rhythm', 'conduction'):
        for code, sources in d[key].items():
            origin = []
            if 'standard' in sources:
                origin.append('全程滑窗')
            if 'central' in sources:
                origin.append(f'中央 {span[0]:g}–{span[1]:g} 秒' if span else '中央窗口')
            rows[key].append('和'.join(origin) + '提示' + LABELS.get(code, '待核对的类别'))
    for key, title in TIMES.items():
        value('intervals_ms', key, title, '毫秒')
    value('respiration', 'rate_bpm', '估算呼吸率', '次/分')
    value('respiration', 'cycle_count', '识别到', '个呼吸周期')
    value('quality', 'score', '信号质量', '分')
    status = d['quality'].get('status')
    if status in ('insufficient', 'basic_checks_passed'):
        rows['quality'].append('信号不足，请重新测量' if status == 'insufficient' else '通过基础检查')
    disagreement = 0
    for item in data.get('conflicts', []):
        key = item['dimension']
        if key == 'beats':
            disagreement = item['count']
            rows[key].append(f'其中 {disagreement} 拍的 CNN 主判和 HGB 复核意见不同，需复核原始波形。'
                             '这些心拍已经计入总数，不是漏算的心拍')
        elif key in ('rhythm', 'conduction'):
            rows[key].append('两个模型对同一时间窗口给出不同提示，请结合原始波形复核')
    return rows, dict(total=total, unknown=counts.get('unknown'), disagreements=disagreement), mismatch



def local_sections(data):
    rows, _, _ = _facts(data)
    return [dict(key=k, title=title, text=('，'.join(rows[k])+'。'+GLOSS[k][0])
                 if rows[k] else '这次没有获得可解释的结果，不能据此判断是否正常。')
            for k, title in TITLES.items()]
