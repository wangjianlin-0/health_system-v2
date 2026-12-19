# 未卜心知 · 家庭心电系统流程框架与详细注解

系统由电脑端完成采集、分析和存储。本人和被授权的亲属通过浏览器访问同一个后端。**本地模型负责识别，固定规则负责安全提示，云端模型负责解释。** 所有分类均为辅助筛查结果。

[高清 PNG](./ECG-System-Flow.png) · [矢量 SVG](./ECG-System-Flow.svg) · [模型与证据](#models) · [家庭共享](#family) · [接口索引](#api)

> 本文描述当前源码的运行逻辑。部署环境、模型文件、采样率、记录时长和服务配置都会影响实际结果。图中分支表示不同条件下的数据去向，不表示所有模型一定执行或并行运行。

## 1. 系统总图

![家庭心电系统从数据接入、质量评估、模型分析到家庭共享的七层流程](./ECG-System-Flow.svg)

### 可编辑的主流程

复制下面的 Mermaid 源码可在支持 Mermaid 的 Markdown 编辑器里修改。实线表示主流程，虚线表示按需请求或用户再次操作。

~~~mermaid
flowchart TD
    U["电脑或手机浏览器 · React / TypeScript"] --> A["FastAPI · 登录鉴权与数据权限"]
    A --> H["硬件采集并保存"]
    A --> F["上传 CSV"]
    A --> R["合成回放"]
    H --> T["创建异步任务，返回任务 ID"]
    F --> T
    R --> T
    T --> P["解析与校验 · 保留原始信号和显示波形"]
    P --> Q{"质量评估与任务模式"}
    Q -->|质量不足| B["跳过分类，保留原因与指导"]
    Q -->|仅质量模式| C["不分类，不生成 AI 报告"]
    Q -->|通过且需要分类| M["本地心拍、节律及窗口复核"]
    M --> E["心率、呼吸等可用指标与固定安全规则"]
    B --> E
    C --> E
    E --> J["融合证据 · 保留来源、时窗与分歧"]
    J --> D{"报告处理"}
    D -->|仅质量或紧急提示| S["保留本地结果"]
    D -->|启用云端| L["DeepSeek · 汇总证据生成报告"]
    D -->|本地模式| K["本地说明"]
    L --> V["校验结构与安全等级，异常时按模式降级"]
    S --> DB[("SQLite 与本地数据目录")]
    K --> DB
    V --> DB
    DB --> UI["本人查看记录、趋势、波形与报告"]
    UI -.-> QC["质量教练 · 本地八项指标与在线解释"]
    UI -.-> MED["术语解释 · 本地缓存或 MedicalAnswer"]
    UI -.->|重新分析| T
    DB --> AUTH{"共享授权有效？"}
    AUTH -->|是| CARE["亲属关怀 · 查看已保存记录"]
    AUTH -->|否| DENY["不返回受保护的记录"]
    classDef cloud fill:#eaf2ff,stroke:#3869aa,color:#183a69
    classDef local fill:#e5f6ef,stroke:#218174,color:#124e46
    classDef warning fill:#fff4e1,stroke:#bc781f,color:#75410b
    class L,QC,MED cloud
    class M,E,J,DB local
    class B,C,DENY warning
~~~

**读图要点**

- 记录的主键是记录 ID。任务 ID 用于跟踪一次分析，采集会话 ID 用于控制一次录制，家庭授权 ID 用于定位一段共享关系，四者不能互换。
- 质量不足与用户主动选择“仅质量”是两种情况。前者说明系统跳过分类的原因，后者明确禁止生成 AI 报告。质量不足时仍可生成关于测量质量的说明。
- 报告在分析期间生成。质量教练的在线说明和医学术语解释由用户展开后请求，不阻塞此前的记录生成。
- 家庭授权可以先于测量建立。图中把授权放在读取记录之前，表示每次读取都需要检查权限。

## 2. 数据如何进入系统

| 入口 | 用户操作 | 后端处理 | 结果 |
|---|---|---|---|
| 实时监测 | 选择串口、开始采集、停止并保存 | ADS1292R 经蓝牙或 USB 串口传输，按会话管理样本 | 预览波形，保存后创建分析任务 |
| 文件导入 | 上传 CSV，填写真实采样率 | 解析支持的列格式，按输入类型处理电压或原始计数 | 标准化信号和原始输入 |
| 合成回放 | 点击“使用合成回放” | 后端生成测试信号，使用联合分析模式 | 无硬件时验证流程 |
| 重新分析 | 在已有记录上点击“重新分析” | 读取原记录的可用输入，提交新任务 | 形成关联记录，便于对照 |

电脑端监测页约每 500 毫秒轮询一次采集状态。此间隔是界面刷新间隔，**不是心电采样率**。例如 500 Hz 表示每秒采集 500 个样本。手机端亲属关怀页使用另一套刷新机制。

### 任务生命周期

~~~mermaid
stateDiagram-v2
    [*] --> pending
    pending --> running: 后台领取
    pending --> cancelled: 排队时取消
    running --> completed: 保存分析结果
    running --> failed: 处理失败
    running --> cancelled: 响应取消请求
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
~~~

提交成功的 HTTP 202 表示服务器已受理。前端随后查询任务状态，完成后再通过记录 ID 打开详情。请求校验失败可能在入队前直接返回错误。运行器使用后台工作线程，记录服务维护任务事件、心跳、取消请求和启动恢复。硬件保存按采集会话复用任务，减少重复提交。

代码入口：[监测页面](../frontend/src/pages/Monitor.tsx) · [文件与任务接口](../business_logic/app/api/analyze.py) · [采集接口](../business_logic/app/api/acquisition.py) · [任务运行器](../business_logic/app/core/runner.py) · [记录服务](../business_logic/app/services/records.py)

## 3. 信号预处理与质量教练

### 3.1 为什么保存两种波形

[信号预处理](../signal_processing/python/ecg_preprocessing.py) 校验采样率、样本数量与有限值。通用入口允许 50–2000 Hz、最多 200000 个样本。该范围仅表示通用处理程序接受输入，各模型还有独立要求。

| 字段 | 用途 |
|---|---|
| `waveform`、`waveform_raw_mV` | 保留原始幅值序列，供后续算法按自身要求处理 |
| `waveform_processed_mV` | 去基线等处理后的波形，供离线查看 |
| `sample_rate_hz`、`duration_sec` | 计算时间坐标及检查窗口长度，时长等于样本数除以采样率 |
| `respiration_waveform`、`status_frames` | 输入存在这些通道时保留，缺失时不能当作正常数据 |

例如，500 Hz、10 秒的记录有 5000 个样本。不能通过修改采样率标签把其他记录伪装成满足输入要求的样本。

### 3.2 八项指标逐项解释

以下数值是[本项目质量算法](../ai_model/quality/coach.py)使用的工程判定条件，**不是临床诊断标准**。质量分数衡量录制质量，不能解读为健康百分比。

| 指标与字段 | 计算或观察对象 | 当前代码如何处理 |
|---|---|---|
| 基线漂移 `baseline_wander` | 低频波动相对整体信号的幅度比 | ≥ 0.35 标为高，提示保持稳定、检查贴合 |
| 工频干扰 `powerline_interference` | 可分析范围内的 50/60 Hz 附近功率相对信号带功率 | 比值 ≥ 0.12 标为高，提示检查周围电源干扰 |
| 运动伪差 `motion_artifact` | 波形相邻点差分中的异常比例 | ≥ 3% 标为高，结合心拍定位一致性判断影响 |
| 平直片段 `flatline` | 波形几乎不变的窗口比例 | ≥ 20% 提示局部平直，≥ 80% 触发质量不足 |
| 电极接触 `lead_off` | 平直片段、极端幅值等间接证据 | 仅提示疑似接触问题，不证明电极已经脱落 |
| 信噪比 `snr` | 估算信号功率与噪声功率之比，单位 dB | 低于 8 为偏低，8 至不足 15 为一般，15 及以上为良好 |
| 心拍定位一致性 `bsqi` | 两种定位方法的匹配程度 | 低于 0.55 触发质量不足，0.55 至不足 0.8 提示复核 |
| 状态帧 `status_frame` | ADS1292R 异常状态字占比 | 有异常时提示，≥ 10% 触发质量不足；未采集时单独标注 |

**bSQI 示例**：若算法 A 定位 10 拍、算法 B 定位 9 拍，其中 9 拍在容差内一一匹配，则 bSQI = 2 × 9 ÷ (10 + 9) ≈ 0.947。它反映检测方法之间的一致性，不能直接当作分类准确率。

**分支判定**：过短、空信号、严重平直、关键状态帧异常或心拍定位不可靠等关键原因码会触发 `insufficient`。仅凭一个警告或总分无法判断是否跳过分类。例如 84.4 分且存在基线波动时，可以同时显示“基础检查通过”和改善建议。

<a id="models"></a>
## 4. 模型选择、指标计算与交叉复核

当前上传、合成回放和页面重新分析使用 `all`。下表同时包含后端支持的其他模式，并不意味着前端为每种模式都提供了按钮。

| 模式 | 逐拍分析 | 节律与中央窗口 |
|---|---|---|
| `all` | CNN 主判、HGB 复核 | 标准 OpenECG + 中央 10 秒蒸馏四分类 |
| `standard_trio` | CNN 主判、HGB 复核 | 标准 OpenECG，不增加中央四分类 |
| `all_with_fourclass` | CNN 主判、HGB 复核 | 标准 OpenECG + 原版中央四分类 |
| `cnn`、`hgb`、`ensemble` | 指定模型或组合 | 同时尝试标准 OpenECG |
| `openecg` | 可用时利用节律模型提供的心拍事件 | 标准分窗分析 |
| `openecg_fourclass`、`openecg_fourclass_cnn` | 后者另加 CNN | 以中央 10 秒四分类为主 |
| `none` | 显式选择时跳过分类 | 仅检查信号质量，不生成 AI 报告 |

~~~mermaid
flowchart TD
    IN["质量通过的信号"] --> MODE{"按模式调度"}
    MODE --> BEAT["逐拍分类 · CNN / HGB"]
    MODE --> RHY["OpenECG · 分窗节律与传导"]
    MODE --> CTR["可选中央 10 秒 · 蒸馏或原版四分类"]
    BEAT --> COUNT["主模型计数与复核分歧"]
    BEAT --> PEAK["R 峰与相邻心拍间隔"]
    RHY --> WIN["保留窗口起止时间和类别来源"]
    CTR --> WIN
    IN --> RESP["如有呼吸通道，分析呼吸周期"]
    COUNT --> JOIN["按维度汇总，保留冲突"]
    PEAK --> JOIN
    WIN --> JOIN
    RESP --> JOIN
    JOIN --> OUT["本地安全提示与结构化证据"]
~~~

### 4.1 三个容易混淆的地方

1. **逐拍分类和整段节律回答不同问题。** CNN 使用 N、S、V、F 等逐拍类别。HGB 的 VF 是合并类别，不表示心室颤动。S 类也不能一律写成已确诊的房性早搏。两个模型标记同一次心拍时不能把数量相加。
2. **中央窗口不能代表整段。** 四分类区分窦性组、房颤组、房室传导阻滞组和束支传导阻滞组。以 30 秒记录为例，中央 10 秒对应约第 10–20 秒。标准分窗与中央复核来源分别保留。
3. **模型不可用不等于正常。** 缺少权重、依赖或不满足输入要求时，应检查模型状态。系统会在条件允许时利用其他心拍事件或独立 R 峰检测计算指标，缺失值不填成 0。

代码入口：[分析主流程](../ai_model/pipeline.py) · [模型工厂](../ai_model/inference/factory.py) · [OpenECG 适配](../ai_model/inference/openecg_adapter.py) · [四分类](../ai_model/inference/openecg_fourclass.py) · [指标归一化](../ai_model/analysis.py) · [呼吸分析](../ai_model/respiration/analyzer.py)

## 5. 安全规则与 JSON 证据

[安全规则](../ai_model/safety/rules.py)按下表顺序处理，第一项命中后返回对应结果。只有输入中实际提供的症状代码才会参与紧急症状匹配。事后补充的备注不能视为已经参与当次分析。

| 优先级 | 安全等级 | 触发依据与处理 |
|---|---|---|
| 1 | `urgent_symptoms` | 明确命中预设紧急症状，优先显示本地提示，不等待云端报告 |
| 2 | `repeat_measurement` | 质量不足，展示检测原因和重新采集建议 |
| 3 | `needs_review` | 规则发现需复核的心拍、节律、传导、心率或呼吸候选 |
| 4 | `reference_only` | 未触发上面规则，仅供参考，不能据此排除疾病 |

### 5.1 证据字段与页面的对应关系

以记录详情接口返回对象为根。以下字段均以 `result.` 开头。

| 字段 | 回答的问题 | 主要展示位置 |
|---|---|---|
| `quality` | 这段信号能否支持分析？ | 信号质量、质量教练 |
| `r_peak_analysis` | R 峰在哪里，定位数据来自哪里？ | 波形标记、心率计算 |
| `beat_analysis` | 各类心拍数量和事件时间是什么？ | 心拍分布与事件表 |
| `rhythm_analysis` | 不同窗口出现了哪些节律或传导候选？ | 模型与风险详情 |
| `rate_analysis` | 平均心率、RR 间期和规则性如何？ | 心率卡片与指标解读 |
| `respiration_analysis` | 是否有可用呼吸数据及长间隔候选？ | 呼吸指标 |
| `safety` | 本地规则给出什么提示？ | 安全信息 |
| `prediction.joint_analysis` | 多模型逐拍比较与中央复核结果是什么？ | 联合模型详情 |
| `prediction.evidence.integrated` | 哪些结论有证据，来源之间是否存在冲突？ | 联合报告输入 |
| `prediction.explanation_detail` | 报告来自哪里，内容是否可用？ | 解读与备注 |

[证据整合器](../ai_model/evidence_integration.py)汇总心率、心拍、节律、传导、间期、呼吸与质量七个维度。中央窗口范围、模型状态和冲突信息分别存放，原始标签和评分保留。

### 5.2 如何核对一份报告

以下为教学示例，字段经过裁剪，不是实际患者数据。

~~~json
{
  "result": {
    "beat_analysis": {
      "total": 73,
      "counts": {"normal": 55, "pac": 1, "pvc": 16}
    },
    "rate_analysis": {"average_bpm": 74.17, "regularity": "regular"},
    "quality": {"status": "basic_checks_passed"},
    "safety": {"level": "needs_review", "urgent": false}
  }
}
~~~

- **数量核对**：55 + 1 + 16 = 72，比总数少 1。先检查完整计数中是否存在其他类别，不替缺失的 1 拍指定分类。
- **分母核对**：若以本段全部 73 拍为分母，16 ÷ 73 ≈ 21.9%。这个数只对应本段模型计数，不代表全天负荷。
- **来源核对**：先确认是否使用 HGB 合并类，再决定如何命名。平均心率、规则性和逐拍分类描述不同维度，报告需分别解释。
- **能力边界**：后端检查 JSON 结构、必填字段和安全等级；还需核对自然语言是否忠实于原始数据。格式校验不能证明每一句话都正确。

## 6. AI 解读、质量说明和医学术语检索

| 功能 | 触发时机 | 发送数据 | 保存或缓存 | 失败处理 |
|---|---|---|---|---|
| 个性化报告 | 分析时，已启用在线提供方 | 选取的汇总指标、分析范围、冲突及安全等级 | 随分析记录保存 | 联合分析有整合证据时可回退本地家庭报告；其他 DeepSeek 失败显示不可用 |
| 质量教练 | 展开面板 | 质量状态、原因码、选定的质量指标 | 进程内 LRU，最多 128 项，重启失效 | 保留本地八项指标和改善建议 |
| 医学术语 | 点击“查看医学解释”且缓存未命中 | 白名单术语组成的通用问题 | SQLite 的 `medical_terms` 表 | 缺少密钥、超时或空结果时显示提示，不写入空答案 |

~~~mermaid
sequenceDiagram
    participant B as 浏览器
    participant A as FastAPI
    participant D as 本地存储
    participant L as DeepSeek
    participant M as MedicalAnswer
    B->>A: 提交分析
    A-->>B: 返回任务 ID
    A->>A: 本地分析并整理证据
    opt 允许在线生成报告
        A->>L: 筛选后的结构化摘要
        L-->>A: 结构化报告或错误
        A->>A: 校验字段，保留本地安全等级
    end
    A->>D: 持久化记录和报告
    B->>A: 查询任务并打开详情
    A-->>B: 返回有权查看的记录
    opt 展开质量教练且允许在线解释
        A->>A: 检查记录权限及内存缓存
        A->>L: 仅未命中时发送质量摘要
        L-->>A: 通俗说明
        A-->>B: 显示说明或本地结果
    end
    B->>A: 点击术语
    A->>D: 查询术语缓存
    alt 已命中
        D-->>A: 正文和来源
    else 未命中
        A->>M: 通用术语问题
        M-->>A: 回答与参考资料
        A->>D: 仅缓存有效答案
    end
    A-->>B: Markdown 排版和参考资料
~~~

**隐私与费用**：个性化报告未直接发送整段波形、逐拍事件流或个人备注，但汇总健康指标仍属于敏感信息。仅在有授权的场景下开启云端服务。演示优先使用合成数据。真实密钥仅放在本地环境变量或被忽略的 `.env` 中。

**历史记录**：打开旧记录主要读取已保存的报告。切换模型后需要重新分析才能生成新报告。质量教练和术语查询是独立接口，不能据此判断报告是否由 DeepSeek 生成。

代码入口：[报告生成器](../ai_model/explanation/generator.py) · [质量解读服务](../business_logic/app/services/quality_coach.py) · [术语缓存服务](../business_logic/app/services/medical_terms.py) · [前端证据映射](../frontend/src/features/analyze/recordFindings.ts) · [详情页](../frontend/src/features/analyze/RecordDetail.tsx)

<a id="family"></a>
## 7. 本地归档与家庭协同

### 7.1 数据存储边界

| 内容 | 保存位置或读取方式 |
|---|---|
| 账号、授权关系、任务、记录、协作内容、审计 | 使用当前服务配置的 SQLite 数据库 |
| 记录分析结果 | 记录载荷中的 JSON，包含指标、模型输出、证据和解读 |
| 波形数据 | 按配置从独立信号表或旧记录载荷读取，可按时间窗口获取 |
| 原始上传文件 | 有原始输入时保存在服务配置的上传目录 |
| 参考资料与解释 | 医学术语使用数据库缓存，质量解读使用进程内缓存 |

普通模式默认数据库为 `runtime/health.sqlite3`。手机热点演示模式使用 `runtime/hotspot-demo/health.sqlite3`。**两套账号、记录和授权关系相互独立**，电脑和手机必须登录同一个服务地址才能看到同一组数据。

### 7.2 家庭授权时序

~~~mermaid
sequenceDiagram
    participant O as 记录所有者
    participant S as 同一台电脑的后端
    participant R as 亲属手机
    O->>S: 登录并按亲属用户名发送邀请
    R->>S: 用独立账号登录并查看收到的邀请
    R->>S: 接受邀请
    S-->>R: 共享关系生效
    O->>S: 采集或导入，保存分析结果
    loop 亲属关怀页约每 10 秒刷新
        R->>S: 请求关怀数据
        S->>S: 核对登录用户与授权状态
        S-->>R: 返回可见的已保存数据
    end
    R->>S: 选择记录并读取波形窗口
    S-->>R: 返回有权访问的波形
    O->>S: 撤回共享授权
    R->>S: 再次请求该关系的数据
    S-->>R: 拒绝后续访问
~~~

**权限方向**：谁发出共享邀请，谁向对方开放自己的记录。对方接受后可以查看共享范围内的数据，双向共享需要分别授权。共享关系可撤回，亲属也可退出。撤回控制后续请求，不能收回此前已经保存的副本。

**四个视窗**：健康概览与门诊便签、心电波形速览、照护清单与留言、提醒台账与联系人。关怀数据在每次请求结束后约 10 秒再刷新；选定波形按记录读取。该流程不是实时转播，也不提供系统级紧急推送保证。

代码入口：[家庭权限](../business_logic/app/services/family.py) · [关怀服务](../business_logic/app/services/family_care.py) · [邀请界面](../frontend/src/pages/Family.tsx) · [亲属关怀](../frontend/src/pages/FamilyCare.tsx) · [数据库连接](../business_logic/app/services/storage.py)

### 7.3 三种运行方式

在项目根目录打开 PowerShell，按实际用途任选一种。命令以已配置的 Windows 虚拟环境和已构建前端为前提。

| 方式 | 启动命令 | 使用条件 |
|---|---|---|
| 本机 | `.\.venv-run\Scripts\python.exe run_pc.py` | 浏览器访问 `http://127.0.0.1:8000` |
| 手机热点 | `.\.venv-run\Scripts\python.exe run_hotspot.py` | 电脑连接手机热点，两端都打开终端打印的 `http://电脑无线IP:8010` |
| Tailscale 私有访问 | `.\.venv-run\Scripts\python.exe run_remote.py` | 需客户端、同一私有网络和 Serve 授权。此前已取消等待授权，未完成异地验证 |

**双设备演示步骤**

1. 手机上开启个人热点，电脑连接该热点。运行 `.\.venv-run\Scripts\python.exe run_hotspot.py --check`，确认无线 IP 和网关。
2. 启动热点服务。HTTP 未加密，只使用可信热点、临时账号和模拟数据。电脑与开热点的手机使用同一个 8010 地址。
3. 分别注册两个账号。电脑端进入“家庭协同”，输入手机端用户名并发送邀请。手机端在“收到的邀请”中接受。
4. 电脑端执行“导入与分析 → 使用合成回放”。任务完成后，手机端打开“亲属关怀”，核对最新记录时间与波形。
5. 电脑端撤回授权，手机端刷新，确认不能继续读取。结束演示后在启动窗口按 Ctrl+C。
6. 若手机打不开页面，核对手机网关、电脑 IP 和 Windows 防火墙允许的源地址。原有放行规则绑定特定地址，热点重连后可能需要更新。不要关闭整个防火墙。

热点脚本限制为电脑无线地址和热点网关地址。其余接入热点的设备默认不在允许范围。此前已完成电脑端 HTTP 访问和未登录接口检查，手机实机联通尚未确认。

<a id="api"></a>
## 8. 主要接口索引

下表路径统一省略前缀 `/api/v1`。除注册和登录等公开入口外，业务请求需要有效登录凭据。路径中的花括号对应实际 ID。

| 用途 | HTTP 方法与相对路径 | 说明 |
|---|---|---|
| 账号 | `POST /auth/register`、`POST /auth/login`、`POST /auth/logout` | 独立账号及会话 |
| 采集设备 | `GET /acquisition/ports`、`POST /acquisition/sessions` | 获取端口、启动采集 |
| 会话控制 | `GET /acquisition/sessions/{sid}`、`POST /acquisition/sessions/{sid}/stop`、`POST /acquisition/sessions/{sid}/save` | 预览、停止和保存 |
| 回放与文件 | `POST /acquisition/replay`、`POST /analyze/ecg` | 创建后台任务 |
| 任务 | `GET /tasks/{task_id}`、`POST /tasks/{task_id}/cancel` | 查询或请求取消 |
| 记录与趋势 | `GET /records`、`GET /records/trends`、`GET /records/{identifier}` | 列表、聚合及详情 |
| 波形与导出 | `GET /records/{identifier}/waveform`、`GET /records/{identifier}/export` | 波形窗口和数据下载 |
| 记录维护 | `PATCH /records/{identifier}`、`POST /records/{identifier}/reanalyze` | 更新备注、重新分析 |
| 质量教练 | `POST /records/{identifier}/quality-coach` | 校验记录可见性后生成质量解读 |
| 术语科普 | `POST /ecg-terms/{term}` | 查询白名单术语 |
| 家庭邀请 | `POST /family/grants`、`GET /family/invitations` | 邀请和查询 |
| 接受与撤回 | `POST /family/invitations/{identifier}/respond`、`DELETE /family/grants/{identifier}` | 处理邀请、撤销共享 |
| 家庭关怀 | `GET /family/care/{grant_id}`、`GET /family/notifications` | 授权视窗与站内通知 |

## 9. 答辩讲解提纲

1. **数据从哪里来？** 系统支持硬件、CSV 和合成回放，三条入口共用任务与分析流程。
2. **信号不可靠时怎么办？** 先做八项质量检查，关键条件不通过时跳过分类，并给出采集改善建议。
3. **多个模型如何协作？** 逐拍分类和节律筛查分工，中央窗口补充复核，结果保留时间范围、来源和冲突。
4. **大模型负责什么？** 使用经过筛选的本地证据生成解释。安全等级由固定规则决定，医学科普另按需检索。
5. **家属怎样了解结果？** 通过独立账号和可撤销授权，在同一服务上查看已保存的记录。热点演示与异地部署需要分别验证。
