# OpenECG codec-v6 模型测试与训练记录

整理日期：2026-11-25。模型版本：openecg 0.11.0 / codec-v6。本文记录模型卡核验、项目三分类评测和公开 CODE-test 四分类独立重评及后续离线训练实验。项目测试结果、模型卡声明和训练候选结果分别列示，避免混用。

## 1. 总体结论

- OpenECG 官方 codec-v6 权重及发布版本已在本机核验，包含 PyTorch、INT8 ONNX 权重和模型卡。
- 项目 PTB-XL 三分类评测使用正常、房颤及其他支持节律三类，fold10 选取300名患者，每类100条。原始模型正确208/300，准确率69.33%，Macro-F1 67.58%，覆盖率99%。
- 使用400名PTB-XL患者训练的四分类输出读出层，在另一批140名患者上选择和校准。于公开CODE-test重建的818例单标签记录上，本地最佳候选准确率91.08%，Macro-F1 70.42%。同一预处理和评分代码下原始codec-v6准确率81.66%、Macro-F1 65.96%。
- 官方模型卡CODE-test声明Macro-F1为76.7%。官方精确病例清单、端到端评分脚本及全部预处理细节未公开，本地结果属于独立重评，不是官方分数复现。
- 候选只用于离线研究评测，尚未替换应用中的官方权重，也不是临床验证。

## 2. 模型职责与输入

OpenECG codec-v6为单导联心电编码器，提供逐采样点的frame、beat和rhythm通道。项目适配器使用节律层，支持500 Hz输入，并以记录级节律为主要结果。官方模型卡报告的节律标签含sinus、avb、paced、afib、bbb和ventricular。

项目自身PTB-XL任务映射为normal、atrial_fibrillation、other_abnormality。这里的other_abnormality只涵盖评测脚本显式支持的非房颤节律码，不代表所有心脏异常。该三分类不能与CODE-test四分类结果直接对照。

四分类读出层训练使用PTB-XL 500 Hz记录II导联前10秒，并按OpenECG入口做秩归一化。CODE-test记录取II导联中心窗口，从400 Hz重采样至500 Hz。层输出在窗口时间维度取平均后作为记录级logits。

## 3. 官方codec-v6模型卡指标

以下为官方声明，非本机重算结果：

| 任务 | 数据与切分 | 官方指标 |
| --- | --- | --- |
| frame波界限 | LUDB validation | Macro-F1 0.855；清理不完整标签后0.867；中位边界时间11.1 ms |
| beat VPC | MIT-BIH DS2 | F1 0.929 |
| rhythm分类 | Lydus hospital test | Macro-F1 0.797 |
| 跨队列四类节律 | CODE-test，818例单标签记录 | sinus / avb / afib / bbb F1为0.931 / 0.778 / 0.846 / 0.513；Macro-F1 0.767 |

本机完成的是项目PTB-XL评测及公开CODE-test独立重评。LUDB、MIT-BIH DS2官方协议尚未复算。Lydus测试数据不公开，无法独立复现。

## 4. 项目PTB-XL三分类复测

数据为PTB-XL v1.0.3官方元数据和500 Hz WFDB记录。fold10作为最终测试划分，按每类100条确定性抽样，共300名互异患者。项目此前模型预测涉及的患者从抽样中排除。阈值使用0.55，质量门控使用hard模式，拒答计为错误。

| 指标 | 结果 |
| --- | ---: |
| 样本数 | 300 |
| 正确数 | 208 |
| Accuracy | 69.33% |
| Macro-F1 | 67.58% |
| 覆盖率 | 99.00% |
| 拒答 | 3 |

主要错误为other_abnormality被预测为normal，共66条；另有跨类别错误及3条质量门控拒答。三分类细节见 `runtime/ptbxl_openecg_doc_fold10_20261125/ptbxl_metrics.json`，逐条预测和抽样名单同目录保存。

## 5. 四分类读出层训练

### 5.1 数据划分与标签

训练记录从PTB-XL folds 1–8患者中按患者隔离抽取，每类100名，共400名患者。验证/校准记录来自fold9，每类35名，共140名患者。fold10未用于这轮训练和候选选择。

PTB-XL标签映射为sinus、avb、afib、bbb四类。CODE-test标签来自Zenodo公开发布的gold_standard.csv。官方模型卡报告818例单标签记录，本地依照标签字段重建单标签集合，共818例；SB和ST映射至sinus，1dAVb映射至avb，AF映射至afib，RBBB/LBBB映射至bbb。多标签冲突记录排除，未标注异常的记录映射至sinus。

### 5.2 训练方法

冻结OpenECG codec-v6波形特征提取器。取rhythm_sample模块输入的时间平均表示，以StandardScaler和多项逻辑回归拟合四分类线性读出层。对照原始rhythm logits与新读出分数的线性混合权重及正则强度，在PTB-XL fold9验证记录上选择。随后仅使用PTB-XL验证集选择类别偏置。最终候选将新读出分数与冻结类别偏置组合，保留原始codec-v6编码器。

扩展实验还比较了补零排除池化、时间均值/标准差/峰值特征、额外AVB样本、RBF核读出及短窗增强。均未超过当前最佳CODE-test Macro-F1。较大的PTB-XL验证分数并不保证跨队列提升。

### 5.3 CODE-test结果

| 类别/指标 | 原始codec-v6 F1 | 最佳候选 F1 | 官方模型卡 F1 |
| --- | ---: | ---: | ---: |
| sinus | 0.894 | 0.953 | 0.931 |
| avb | 0.581 | 0.491 | 0.778 |
| afib | 0.750 | 0.727 | 0.846 |
| bbb | 0.414 | 0.645 | 0.513 |
| Macro-F1 | 0.660 | 0.704 | 0.767 |
| Accuracy | 0.817 | 0.911 | 未列为模型卡主指标 |

候选在sinus及bbb上有提升，avb及afib F1下降。Macro-F1较本地原始模型提高4.46个百分点，距官方模型卡数值仍差6.28个百分点。官方评测的确切窗口截取和记录级聚合未完整公开，数字差异可能包含协议差异。

最佳候选参数位于 `runtime/openecg_training/best_candidate/readout.npz`，报告位于同目录 `training_report.json`，逐例分数位于 `code_test_predictions.npz`。训练脚本为 `ai_model/eval/openecg_train_readout.py`。

## 6. 额外患者验证与优化实验

另冻结80名此前未用于候选训练或校准的PTB-XL fold9患者，类别为normal、avb、afib、bbb各20名。冻结候选Macro-F1为0.832，原始模型为0.559。该结果是PTB-XL分布内补充验证，不替代外部CODE-test，也因样本量有限而有较大不确定性。完整结果见 `runtime/openecg_training/expanded_avb/additional_validation.json`。

训练集增补AVB患者后，PTB-XL验证Macro-F1为0.908，但CODE-test Macro-F1为0.553，显示跨队列泛化未改善。加入时序离散度特征后CODE-test Macro-F1为0.648。排除补零池化并沿用此前冻结偏置后Macro-F1为0.702。实验参数及结果保留在 `runtime/openecg_training/` 对应实验子目录。

## 7. 复现步骤

以下命令从仓库根目录运行，依赖使用 `.venv-run`：

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_official_audit
```

该命令核验OpenECG版本、模型卡和模型文件哈希。

PTB-XL三分类完整复测结果位于 `runtime/ptbxl_openecg_doc_fold10_20261125/`。该输出由 `ai_model.eval.ptbxl_patient_eval` 生成，包括冻结抽样清单、逐条预测、指标、错误分析和患者fold清单。

CODE-test训练与重评的输入清单位于 `runtime/openecg_training/ptbxl_manifest.json`，公开数据归档位于本地 `runtime/openecg_training/code-test.zip`，其MD5为 `cef8fe457abf4b8f66a34dc1269b4ced`。独立运行训练及评测：

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_train_readout `
  --manifest runtime/openecg_training/ptbxl_manifest.json `
  --records-root runtime/ptbxl_eval `
  --output-dir runtime/openecg_training/reproduced `
  --code-ecg runtime/openecg_training/code-test/data/ecg_tracings.hdf5 `
  --code-labels runtime/openecg_training/code-test/data/annotations/gold_standard.csv
```

脚本从冻结manifest和原始信号重新提取特征并训练，不覆盖已保存最佳候选。CODE-test必须仅用于一次最终外部评估；由于本工作中已经多轮检查CODE-test，后续模型选择应另找未查看的外部队列。

## 8. 自动化检查与交付边界

本轮OpenECG适配与PTB-XL评测相关单元测试11项通过。测试验证代码接口和评测逻辑，不代表准确率验收。

应用的导入与重分析可显式选择「OpenECG 四分类候选」。适配器使用 500 Hz 单导联原始 mV 的中央 10 秒窗口，与 CODE-test 实验的选窗方式一致。SQLite 保存模型版本、权重校验值、窗口范围和四类原始分数。历史记录仍可按其原模型读取，候选分数未经概率校准。候选指标来自上述离线实验，仍需使用新的外部患者集独立验证。

## 9. 结构、参数与 CPU 后端对照

`a_native` 使用原始 codec-v6 在四个目标类别上的输出。`b_without_bias` 只使用冻结的线性分类头，用来单独观察结构改动。`b_current` 在相同线性头上加上已部署的类别偏置。`c_selected` 从 B 出发，在固定的 PTB-XL 开发划分上分别扫描 AVB 偏置和逻辑回归参数 C。验证集筛选要求 AVB F1 增长、房颤 F1 保持、Macro-F1 下降最多 1 个百分点。留出集和 CODE-test 的数据在参数锁定后才进入评分。

以下命令同时输出留出验证、CODE-test 历史对照和 CPU 基准。留出清单使用 `record_path`、`record_id`、`patient_id`、整数 `label`（按 sinus、avb、afib、bbb 顺序）和 `split: "test"`。每患者一条，并与开发患者隔离。导出 B 的 ONNX 需要评测环境另外安装 `onnx`。省略 `--onnx` 可只运行 PyTorch CPU。

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_fourclass_experiment `
  --manifest runtime/openecg_training/ptbxl_manifest.json `
  --records-root runtime/ptbxl_eval `
  --holdout-manifest runtime/openecg_training/fourclass_holdout_v1/holdout_manifest.json `
  --holdout-root runtime/openecg_training/fourclass_holdout_v1 `
  --code-ecg runtime/openecg_training/code-test/data/ecg_tracings.hdf5 `
  --code-labels runtime/openecg_training/code-test/data/annotations/gold_standard.csv `
  --output-dir runtime/openecg_training/fourclass_ablation_reproduced `
  --threads 1 --timing-runs 50 --onnx
```

`report.json` 记录候选选择、参数量、逐类指标、混淆矩阵、每版的 CPU 中位耗时与 P95，并记录 B 的 PyTorch 与 ONNX 分数一致性。`predictions.npz` 保留逐条分数和样本索引，`c_selected.npz` 保留 C 参数。计时包含秩归一化和单条模型评分，模型已预热。报告中的 CODE-test 是同一公开集的历史复测，额外 PTB-XL 留出集用来核对选中的参数。实验脚本不修改网页的模型选择。

2026-11-29 本地实测见 `runtime/openecg_training/fourclass_ablation_20261129/report.json`。

- 验证集选择 `C=0.3`，沿用 B 的类别偏置。AVB F1 从 0.875 升至 0.892。
- PTB-XL fold10 留出集 72 名患者，每类 18 名。A、无偏置 B、当前 B、C 的 Macro-F1 依次为 68.73%、98.61%、97.26%、95.87%。相同版本在历史 CODE-test 818 条记录上的 Macro-F1 依次为 65.96%、67.71%、70.42%、67.19%。C 在两组复验中均低于当前 B，保留 B 作为网页现用版本。
- 当前 B 的线性头有 516 个参数，另有 4 个类别偏置。导出的 ONNX 在 24 条检查记录上与当前 B 的预测类别全部一致，最大分数差约为 0.0000032。本机单线程预热后，每个版本计时 50 次。B 的 PyTorch/ONNX 中位耗时分别为 163.6/150.1 ms，P95 分别为 244.2/179.9 ms。

## 10. 优化历史与第二轮 AVB 调参

第一轮结构优化已封存至 `artifacts/model_optimization/01-structure-optimization.zip`。归档包含原汇报、逐条预测、实验清单、参数和 ONNX 权重。ZIP 内的 `manifest.json` 记录各项 SHA-256，供后续对照。

第二轮沿用 B 的编码器和线性头。将原生节律头的 AVB 分数减去其他三类分数的 log-sum-exp，计算 AVB 相对分数。用开发数据的中位数和四分位距做尺度归一化，限幅至 −2 至 +2，再对 B 的 AVB 分数加上 `weight × 归一化相对分数 + bias`。其他三类分数沿用 B。该验证考察 B 的判分与类别权衡，四分类的输入、窗口和标签保持一致。

固定 PTB-XL fold9 和已多次使用的 CODE-test 为开发对照。两组中 AVB F1 都须上升，房颤 F1 和 Macro-F1 都须持平或上升。搜索 72 组参数，有 2 组入选。选中 `weight=0.25`、`bias=-0.5`，保存为锁定候选。两组开发对照的 Macro-F1 分别从 92.01% 到 92.74% 和从 70.42% 到 71.39%。两组数据均参与参数选择。

跨队列复验使用 [PhysioNet Georgia G12EC](https://physionet.org/content/challenge-2021/1.0.3/) 的 500 Hz 公开记录，每类 30 条，固定种子抽样，每条截取 II 导联中央 10 秒。标签依据挑战赛发布的 SNOMED 代码，排除同时匹配多个目标异常组的记录。公开头文件缺少患者标识，因此统计以记录为单位。更换默认配置的判据为配对分层 bootstrap 的 Macro-F1 增益 95% 区间下界大于零、AVB F1 上升、房颤 F1 持平或上升。

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_retune_avb select `
  --phase1-predictions runtime/openecg_training/fourclass_ablation_20261129/predictions.npz `
  --lock-output runtime/openecg_training/phase2_reproduced/candidate_lock.json
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_georgia_sample `
  --output-dir runtime/openecg_training/phase2_reproduced/georgia --per-class 30
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_retune_avb verify `
  --lock runtime/openecg_training/phase2_reproduced/candidate_lock.json `
  --manifest runtime/openecg_training/phase2_reproduced/georgia/manifest.json `
  --records-root runtime/openecg_training/phase2_reproduced/georgia/records `
  --output-dir runtime/openecg_training/phase2_reproduced/results
```

2026-11-29 复验结果保存在 `runtime/openecg_training/phase2_avb/results/report.json`。

- 120 条记录中，B 正确 89 条，调参候选正确 90 条。Macro-F1 从 73.28% 升至 74.00%，增益 0.72 个百分点，95% 区间为 0.00 至 2.25 个百分点。
- 候选修正了一条窦性组误报为 AVB 的记录。AVB 的精确率从 70.73% 升至 72.50%，召回率维持 96.67%，F1 从 81.69% 升至 82.86%。房颤 F1 维持 69.39%。
- 由于增益区间包含零，网页继续使用第一轮的 B 版本。第二轮参数、测试清单、逐条分数和报告独立归档于 `artifacts/model_optimization/02-avb-parameter-optimization.zip`。

## 11. 第三轮房颤漏判优化

第二轮 Georgia 的 30 条房颤记录中，B 检出 17 条，漏判 13 条。漏判里有 6 条被分为 AVB，7 条被分为窦性组。本轮只复核 B 判为 AVB 的记录，参数锁定后再运行新外部队列。

使用同一冻结编码器输出的两组分数。原生头的房颤分数需比它的其他类别最高分至少高 1 分，同时 B 的 AVB 分数与房颤分数之差不得超过 4 分。两项条件都满足时，房颤分数提升至略高于 AVB，在四分类中取代该判定。这里的分差属于模型原始分数。

在历史 PTB-XL fold9、CODE-test 和 Georgia 上搜索 110 组阈值，53 组符合筛选条件。选中参数使历史 Georgia 的房颤召回率从 56.67% 提升至 70.00%，精确率从 89.47% 降至 87.50%。同时历史 CODE-test Macro-F1 从 70.42% 升至 72.03%，PTB-XL fold9 从 92.01% 降至 91.23%。三组历史数据均参与选择。外部复验采用此前未用于项目评测的 [Chapman-Shaoxing 公开记录](https://physionet.org/content/challenge-2021/1.0.3/training/chapman_shaoxing/)，每类 30 条，截取 II 导联中央 10 秒，比较 B、第二轮 AVB 候选和本轮房颤候选。

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_retune_afib select `
  --phase1-predictions runtime/openecg_training/fourclass_ablation_20261129/predictions.npz `
  --georgia-development runtime/openecg_training/phase3_afib/georgia_development.npz `
  --lock-output runtime/openecg_training/phase3_reproduced/candidate_lock.json
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_georgia_sample `
  --collection chapman_shaoxing --output-dir runtime/openecg_training/phase3_reproduced/chapman --per-class 30
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_retune_afib verify `
  --lock runtime/openecg_training/phase3_reproduced/candidate_lock.json `
  --phase2-lock runtime/openecg_training/phase2_avb/candidate_lock.json `
  --manifest runtime/openecg_training/phase3_reproduced/chapman/manifest.json `
  --records-root runtime/openecg_training/phase3_reproduced/chapman/records `
  --output-dir runtime/openecg_training/phase3_reproduced/results
```

120 条 Chapman-Shaoxing 复验记录的结果如下，三种配置均基于同一批波形。

- 当前 B 的准确率为 82.50%，Macro-F1 为 82.08%，房颤召回率为 83.33%（25/30）。
- 第二轮 AVB 候选的准确率为 83.33%，Macro-F1 为 82.91%，房颤召回率为 86.67%（26/30）。
- 第三轮房颤候选的准确率为 85.83%，Macro-F1 为 85.30%，房颤召回率为 100%（30/30）。相对当前 B，候选纠正 5 条房颤漏判，也使 1 条 AVB 误判为房颤。房颤精确率从 96.15% 降至 93.75%，房颤 F1 从 89.29% 升至 96.77%。

相对 B 的 Macro-F1 点估计增加 3.22 个百分点，记录级配对分层 bootstrap 的 95% 区间为 −0.11 至 +7.35 个百分点。区间包含零，网页继续使用 B。第三轮结果写入 `runtime/openecg_training/phase3_afib/results/report.json`，阈值、测试清单和逐条预测另存于 `artifacts/model_optimization/03-afib-recall-optimization.zip`。

## 12. 第四轮跨导联知识蒸馏与 PEFT

参考 [X-LeadGen](https://arxiv.org/abs/2611.18665) 的十二导联到单导联训练思路，将任务适配为四分类及 II 导联输入。教师采用 [ECGFounder](https://github.com/PKUDigitalHealth/ECGFounder) 的公开十二导联预训练权重，严格校验 Hugging Face 发布文件的 SHA-256，冻结 RegNet 编码器，用 1024 维表示训练新的四分类逻辑回归头。

原 PTB-XL 开发名单的 400 条训练记录和 140 条验证记录均保留 12 导联、500 Hz、10 秒波形。对每条记录提取教师十二导联表示和 OpenECG 单导联表示。教师使用官方微调代码的滤波和整体 z-score 归一化，学生沿用 B 的秩归一化规则。

学生在 OpenECG 最终特征卷积（128 × 128 × 5）引入 rank=4、alpha=4 的 LoRA 权重更新，连同 128 → 4 分类头共训练 3588 个参数。训练时使用精确的卷积偏移均值缓存减少重复计算。输出时可将低秩更新合并回真实卷积权重，通过单导联原波形推理。

三组对照均使用 AdamW、30 轮、batch size 32，低秩层学习率 0.0005、分类头 0.001、weight decay 0.001。监督组使用交叉熵，类别分数蒸馏组使用交叉熵与 KL 散度各 0.5、温度 3，联合蒸馏组额外加入 0.1 权重的 32 维特征余弦损失。各组按验证集 Macro-F1 保留最佳训练轮。

开发验证集的 Macro-F1 分别为教师 89.32%、原 B 92.01%、监督 PEFT 94.23%、类别分数蒸馏 93.56%、联合蒸馏 93.56%。两组蒸馏候选持平，按预先约定的顺序锁定类别分数蒸馏（第 2 轮训练）。

独立患者复验使用 PTB-XL folds 1–8 中此前未用于项目评估的 160 名患者，每类 40 名，排除已知开发及历史评估患者。该名单在模型选择前固定。另复算此前 Georgia 与 Chapman-Shaoxing 的记录作为历史跨数据集对照。

从仓库根目录执行复现命令，教师公开权重及官方源码位置见 `runtime/openecg_training/phase4_distill/ecgfounder/sources.json`。

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_distill_features teacher `
  --manifest runtime/openecg_training/ptbxl_manifest.json --records-root runtime/ptbxl_eval `
  --founder-dir runtime/openecg_training/phase4_distill/ecgfounder --output runtime/openecg_training/phase4_teacher_reproduced.npz
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_distill_features student `
  --manifest runtime/openecg_training/ptbxl_manifest.json --records-root runtime/ptbxl_eval `
  --output runtime/openecg_training/phase4_student_reproduced.npz
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_crosslead_distill train `
  --manifest runtime/openecg_training/ptbxl_manifest.json `
  --student-features runtime/openecg_training/phase4_student_reproduced.npz `
  --teacher-features runtime/openecg_training/phase4_teacher_reproduced.npz `
  --output-dir runtime/openecg_training/phase4_training_reproduced
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_crosslead_distill verify `
  --training-dir runtime/openecg_training/phase4_training_reproduced --manifest runtime/openecg_training/ptbxl_manifest.json `
  --holdout-manifest runtime/openecg_training/phase4_distill/holdout/holdout_manifest.json `
  --holdout-root runtime/openecg_training/phase4_distill/holdout/records `
  --historical-manifest runtime/openecg_training/phase2_avb/georgia/manifest.json `
  --historical-manifest runtime/openecg_training/phase3_afib/chapman/manifest.json `
  --output-dir runtime/openecg_training/phase4_results_reproduced
```

160 名新患者上的 Macro-F1 分别为当前 B 83.47%、监督 PEFT 85.56%、类别分数蒸馏 86.23%、联合蒸馏 86.23%。锁定候选将准确率从 83.75%（134/160）提升至 86.25%（138/160），四类 F1 分别从 86.75%、73.97%、90.24%、82.93% 提升到 90.00%、77.50%、91.36%、86.08%。

历史 Georgia 的 Macro-F1 从 73.28% 升至 75.17%，历史 Chapman-Shaoxing 从 82.08% 降至 80.36%。新患者 Macro-F1 增益 2.76 个百分点，记录/患者配对 bootstrap 95% 区间为 −1.09 至 +6.64 个百分点。三组候选均通过实际合并 LoRA 权重的波形推理复核，各队列各选 12 条记录进行对照。网页继续采用 B。报告及逐条预测位于 `runtime/openecg_training/phase4_distill/results/`，第四轮完整训练参数、候选权重及特征缓存独立归档于 `artifacts/model_optimization/04-crosslead-distillation.zip`。

## 13. 第五轮多数据集蒸馏与域对抗

针对第四轮在 Georgia 与 Chapman 上表现不一致的问题，从第四轮锁定的类别分数蒸馏权重继续训练。将第二、三轮已有的两组外部数据转为开发集，各自按类抽 20 条训练和 10 条验证。加上原 PTB-XL 开发数据后，共有 560 条训练记录、220 条验证记录。Georgia 与 Chapman 的公开记录缺少可核对的患者标识，因此按记录划分。

十二导联教师的逻辑回归头使用按数据集均衡的样本权重，按三个开发验证集等权 Macro-F1 选择 C。单导联学生每批从三个训练来源各抽取 12 条记录。沿用 0.5 交叉熵、0.5 蒸馏损失和温度 3，将 LoRA 与分类头学习率分别设为 0.00025、0.0005。设置三组对照，域对抗损失权重分别为 0、0.05、0.15。域对抗通过 128 → 32 → 3 的来源分类器和梯度反转，使编码器学习较难区分来源的特征。

开发验证集等权 Macro-F1：当前 B 为 85.13%，第四轮蒸馏版为 87.48%，新十二导联教师为 92.47%，三组新学生均为 91.58%。三组成绩持平，按固定顺序锁定均衡蒸馏候选（域对抗权重 0，第 8 轮训练）。三个候选都保留独立权重用于新外部记录对照。

外部复验采用 Georgia g3 起和 Chapman-Shaoxing g3 起的公开文件，各四类 30 条，固定种子 20261217，排除第二、三轮已有记录。原始记录、病例列表和波形校验值保存在 `runtime/openecg_training/phase5_domain/`。

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_domain_distill cache `
  --student-features runtime/openecg_training/phase4_distill/student_features.npz `
  --teacher-features runtime/openecg_training/phase4_distill/teacher_features.npz `
  --manifest runtime/openecg_training/ptbxl_manifest.json `
  --founder-dir runtime/openecg_training/phase4_distill/ecgfounder `
  --historical-manifest runtime/openecg_training/phase2_avb/georgia/manifest.json `
  --historical-manifest runtime/openecg_training/phase3_afib/chapman/manifest.json `
  --output-dir runtime/openecg_training/phase5_development_reproduced
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_domain_distill train `
  --cache runtime/openecg_training/phase5_development_reproduced `
  --phase4 runtime/openecg_training/phase4_distill/training/distill_logits.pt `
  --output-dir runtime/openecg_training/phase5_training_reproduced
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_domain_distill verify `
  --training-dir runtime/openecg_training/phase5_training_reproduced `
  --phase4 runtime/openecg_training/phase4_distill/training/distill_logits.pt `
  --split runtime/openecg_training/phase5_development_reproduced/split.json `
  --holdout-manifest runtime/openecg_training/phase5_domain/georgia/manifest.json `
  --holdout-manifest runtime/openecg_training/phase5_domain/chapman/manifest.json `
  --output-dir runtime/openecg_training/phase5_results_reproduced
```

2026-12-17 新外部记录复验完成。Georgia 120 条来自 g3，Chapman-Shaoxing 120 条来自 g3（113 条）和 g4（7 条）。

- Georgia 的 Macro-F1 为当前 B 80.31%、第四轮 80.33%、第五轮 85.78%，第五轮正确 103/120 条。对第四轮的增益约 5.46 个百分点。
- Chapman-Shaoxing 的 Macro-F1 为当前 B 77.62%、第四轮 77.25%、第五轮 87.04%，第五轮正确 105/120 条。对第四轮的增益约 9.79 个百分点。
- 两数据集等权平均 Macro-F1 为当前 B 78.96%、第四轮 78.79%、第五轮 86.41%。240 条总体准确率为 B 80.00%、第四轮 79.58%、第五轮 86.67%（208/240）。合并 Macro-F1 相对第四轮的配对 95% 区间为 +3.24 至 +12.23 个百分点。
- 第五轮锁定候选的四类合并 F1 为窦性组 83.08%、AVB 94.21%、房颤 87.60%、BBB 81.48%。域对抗权重 0.05、0.15 两组与均衡蒸馏组在此轮复验分类指标持平。

第五轮候选通过预先指定的复验判据。所有候选通过实际合并 LoRA 后的单导联波形推理检查，每个队列抽 12 条，类别结果一致。三项专项回归测试通过。第五轮独立归档于 `artifacts/model_optimization/05-multidomain-distillation.zip`，现用网页 B 可与独立候选权重继续对照。复验以公开记录为单位，归档保留来源清单和原始分数。

## 14. 第六轮单导联心电形态与节律融合

第五轮在 240 条外部记录中有 16 条 BBB 漏检，其中 12 条被判为窦性组。本轮参考 [CNN–Transformer 形态与时序双分支](https://doi.org/10.3389/fcvm.2026.1802210) 及 [心电波形语义分割](https://doi.org/10.1093/ehjdh/ztag122) 的研究思路，将 OpenECG v6 已有的 P/QRS/T 分割结果和单导联原波形用于新特征分支。

冻结第五轮均衡知识蒸馏权重及 rank=4 LoRA。对同一段 500 Hz、10 秒 II 导联数据，提取 128 维原节律表示、20 维形态与间期特征，以及可选的 64 维中位心拍模板。20 维特征包含 QRS 时宽分布、P 波配对情况、PR/QT 间期、RR 离散度、QRS 振幅比例、过零次数、斜率、能量和模板质量。缺失波段用零值与配对计数表达。训练使用训练集标准化统计量，输出冻结第五轮原始分数加上新分支的四类残差。波形分割得到的间期和形态值仅作为模型特征，未进行独立的临床间期测量验证。

开发继续使用第五轮的 560 条训练、220 条验证记录，原始信号重新提取的 OpenECG 特征通过第五轮缓存一致性校验。训练固定随机种子 20261218，AdamW 学习率 0.001，weight decay 0.001，dropout 0.2，最多 30 轮，每批三个来源各 12 条。损失为 0.75 加权交叉熵与 0.25 十二导联教师蒸馏损失，温度 3。根据开发集等权 Macro-F1 锁定融合方案，平分时比较最差来源 Macro-F1、平均 BBB F1。

| 开发对照 | 新增可训练参数 | 最佳轮次 | 三来源等权 Macro-F1 | 平均 BBB F1 |
| --- | ---: | ---: | ---: | ---: |
| 第五轮冻结基线 | 0 | — | 91.58% | 91.35% |
| 仅形态分支 | 2,740 | 29 | 84.70% | 82.56% |
| **20 维间期与形态融合** | **4,276** | **19** | **92.19%** | **92.23%** |
| 加入 64 维心拍模板的融合 | 5,812 | 1 | 90.64% | 91.35% |
| 完整波形融合 + BBB 权重 1.4 | 5,812 | 1 | 90.41% | 90.93% |

锁定 `interval_fusion`。在开发验证中最差来源 Macro-F1 从 87.10% 增至 89.63%，等权平均增加 0.61 个百分点。较高维的波形模板方案在目前小样本训练集上验证表现较弱。

第五轮已经评测过的 Georgia、Chapman 共 240 条记录仅作为历史对照。结果如下。

| 历史指标 | 第五轮 | 第六轮间期融合 | 差值（百分点） |
| --- | ---: | ---: | ---: |
| 准确率 | 86.67% | 86.67% | 0.00 |
| 合并 Macro-F1 | 86.59% | 86.66% | +0.06 |
| BBB 召回率 | 73.33%（44/60） | 81.67%（49/60） | +8.33 |
| BBB F1 | 81.48% | 85.96% | +4.48 |
| 窦性组精确率 | 77.14% | 80.30% | +3.16 |
| AVB F1 | 94.21% | 90.32% | −3.89 |
| AFIB F1 | 87.60% | 86.21% | −1.40 |

BBB 误判为窦性组从 12 条降为 7 条。历史合并 Macro-F1 配对分层 bootstrap 的 95% 区间为 −3.29 至 +3.37 个百分点。Georgia Macro-F1 从 85.78% 降至 84.75%，Chapman 从 87.04% 升至 88.27%。因此须以新外部记录判断总体收益。

运行命令（在仓库根目录执行）如下。

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_morphology_fusion cache
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_morphology_fusion train --epochs 30
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_morphology_fusion historical
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_morphology_fusion fresh
```

新测试集使用 PhysioNet Challenge 2021 的 Georgia 与 Chapman-Shaoxing g5 起公开记录，种子 20261218，每个来源各四类 30 条，排除第二、三、五轮已用记录。锁定判据要求合并 Macro-F1 的配对 95% 区间下限大于零、两来源 Macro-F1 均不下降、合并 BBB 召回率提升。

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_georgia_sample `
  --collection georgia --output-dir runtime/openecg_training/phase6_morphology/georgia `
  --per-class 30 --seed 20261218 --start-group 5 `
  --exclude-manifest runtime/openecg_training/phase2_avb/georgia/manifest.json `
  --exclude-manifest runtime/openecg_training/phase5_domain/georgia/manifest.json
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_georgia_sample `
  --collection chapman_shaoxing --output-dir runtime/openecg_training/phase6_morphology/chapman `
  --per-class 30 --seed 20261218 --start-group 5 `
  --exclude-manifest runtime/openecg_training/phase3_afib/chapman/manifest.json `
  --exclude-manifest runtime/openecg_training/phase5_domain/chapman/manifest.json
```

新外部复验完成。Georgia 120 条均来自 g5，Chapman-Shaoxing 120 条来自 g5（107 条）及 g6（13 条）。以下结果为同一批新记录的直接比较。

| 新外部指标 | 网页 B | 第五轮 | 第六轮间期融合 | 第六轮相对第五轮（百分点） |
| --- | ---: | ---: | ---: | ---: |
| 准确率 | 72.92% | 81.67%（196/240） | 83.75%（201/240） | +2.08 |
| 合并 Macro-F1 | 71.64% | 81.52% | 83.69% | +2.18 |
| 等权来源 Macro-F1 | 71.32% | 81.47% | 83.66% | +2.19 |
| BBB 召回率 | 40.00% | 66.67%（40/60） | 80.00%（48/60） | +13.33 |
| BBB 精确率 | 92.31% | 90.91% | 85.71% | −5.19 |
| BBB F1 | 55.81% | 76.92% | 82.76% | +5.84 |
| 窦性组精确率 | 62.65% | 72.46% | 81.03% | +8.57 |
| 窦性组 F1 | 72.73% | 77.52% | 79.66% | +2.14 |
| AVB F1 | 78.01% | 81.30% | 81.30% | 0.00 |
| AFIB F1 | 80.00% | 90.32% | 91.06% | +0.73 |

第六轮将 BBB 漏判为窦性组的数量从 15 条降至 7 条，并使总体正确数增加 5 条。窦性召回率从 83.33% 降至 78.33%，BBB 精确率也有所下降。在两来源上，Georgia Macro-F1 从 82.51% 降至 79.89%，其 BBB 召回率保持 73.33%。Chapman-Shaoxing Macro-F1 从 80.44% 增至 87.44%，BBB 召回率从 60.00% 增至 86.67%。合并 Macro-F1 的配对记录级 bootstrap 95% 区间为 −0.90 至 +5.28 个百分点。

同一 CPU 四线程、预热后逐窗口测量 12 次，新队列第五轮和第六轮推理延迟中位数分别为 19.44 ms、16.48 ms，P95 分别为 25.36 ms、17.12 ms。第五轮的实测入口会复制 codec 并合并 LoRA，第六轮采用同等卷积统计量更新的缓存推理入口，因此该耗时仅代表各自当前实现的实测延迟。间期融合候选保存了 38,745 字节权重，第五轮权重为 18,753 字节。两个新来源各 12 条原波形推理与批量特征推理一致（最大分数偏差 0）。13 项针对 OpenECG 四分类、蒸馏和形态融合的回归测试全部通过。

第六轮提升了新记录上的 BBB 召回率和合并指标，但置信区间包含零且 Georgia 表现下降，未达到预先指定的全面替换条件。第五轮继续作为当前研究基线，网页仍使用 B。第六轮完整训练权重、特征缓存、历史和新外部对照预测、原始数据来源清单及代码独立归档于 `artifacts/model_optimization/06-morphology-fusion.zip`。逐条结果位于 `runtime/openecg_training/phase6_morphology/fresh_results/`。

## 15. 第七轮束支阻滞亚型多任务学习

第六轮新外部队列的 60 条 BBB 记录包含 11 条仅有 LBBB 标签、46 条仅有 RBBB 标签和 3 条同时带两个标签的记录。第六轮识别为 BBB 的数量分别为 9、36 和 3 条，12 条漏判中有 10 条来自仅有 RBBB 标签的组。该结果支持在训练阶段增加束支阻滞亚型监督。

将 PTB-XL 的 CLBBB/CRBBB 和 PhysioNet Challenge 2021 的对应公开诊断编码映射为两个辅助目标。保留第五轮跨导联蒸馏权重、第六轮间期融合权重及四分类接口。在冻结的第六轮输出上增加 24 维局部形态表示，以及与 128 维节律特征融合的 48 → 32 维共享表示。共享表示分别连接四分类残差和 LBBB、RBBB 两个辅助输出，辅助损失仅作用于 BBB 训练记录，同时带两个亚型标签时两个辅助目标均为正例。

各对照均将第五、六轮外部记录重新划为开发记录，每来源、每轮、每类 20 条用于训练，10 条用于验证。原开发的分割保持，合计 880 条训练及 380 条验证记录。训练中的 BBB 共 220 条（LBBB only 97、RBBB only 118、双标签 5），验证 BBB 共 95 条（分别为 25、68、2）。这些历史记录不参与第七轮独立评估。

固定种子 20261219，AdamW 学习率 0.0006，weight decay 0.001，dropout 0.2，最多 30 轮，每批三个来源、四类各抽 4 条，共 48 条。训练沿用冻结第六轮分数作为蒸馏锚点，基础损失为 0.9 交叉熵加 0.1 KL 散度，温度 3。多任务组增加 0.25 亚型二元交叉熵，监督对比学习系数 0.08、温度 0.15，困难样本组将冻结基线误判的训练记录交叉熵加权为 1.5。其余样本权重为 1.0。

| 扩充开发验证集 | 新增参数（含辅助头） | 最佳轮次 | 等权 Macro-F1 | 最差来源 Macro-F1 | RBBB-only 召回率 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 第五轮基线 | 0 | — | 86.84% | 82.25% | 79.41% |
| 第六轮间期融合 | 0 | — | 87.79% | 82.33% | 83.82% |
| 监督扩充对照 | 9,822 | 29 | 88.77% | 82.33% | 82.35% |
| **间期多任务** | **9,822** | **18** | **89.40%** | **83.28%** | **83.82%** |
| 波形多任务 | 11,358 | 21 | 89.38% | 83.99% | 85.29% |
| 波形多任务 + 对比学习 | 11,358 | 14 | 88.37% | 83.22% | 83.82% |
| 波形多任务 + 对比学习 + 困难加权 | 11,358 | 24 | 88.34% | 82.28% | 83.82% |

候选按三来源等权 Macro-F1 选择，平分比较最差来源 Macro-F1、RBBB-only 召回率，锁定 `interval_multitask` 第 18 轮。其三来源验证 Macro-F1 为 PTB-XL 94.96%、Georgia 83.28%、Chapman-Shaoxing 89.96%。与第六轮同一开发验证集比较，等权 Macro-F1 提升 1.62 个百分点。更复杂的波形、对比及困难加权对照也保留权重。

新独立测试集使用 Georgia 与 Chapman-Shaoxing g7 起公开记录，每来源 30 条/类，排除所有历史开发和外部记录。复验判据为相对第五轮合并 Macro-F1 配对 95% 区间下限大于零、两个来源 Macro-F1 均不下降、BBB 召回率提升，同时合并 Macro-F1 至少达到第六轮候选。

运行命令（仓库根目录）如下。

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_subtype_training cache
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_subtype_training train --epochs 30
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_subtype_training verify
```

新名单的下载命令如下。

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_georgia_sample `
  --collection georgia --output-dir runtime/openecg_training/phase7_subtypes/georgia `
  --per-class 30 --seed 20261219 --start-group 7 --workers 20 `
  --exclude-manifest runtime/openecg_training/phase2_avb/georgia/manifest.json `
  --exclude-manifest runtime/openecg_training/phase5_domain/georgia/manifest.json `
  --exclude-manifest runtime/openecg_training/phase6_morphology/georgia/manifest.json
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_georgia_sample `
  --collection chapman_shaoxing --output-dir runtime/openecg_training/phase7_subtypes/chapman `
  --per-class 30 --seed 20261219 --start-group 7 --workers 20 `
  --exclude-manifest runtime/openecg_training/phase3_afib/chapman/manifest.json `
  --exclude-manifest runtime/openecg_training/phase5_domain/chapman/manifest.json `
  --exclude-manifest runtime/openecg_training/phase6_morphology/chapman/manifest.json
```

独立复验完成。Georgia 120 条均来自 g7，Chapman-Shaoxing 120 条来自 g7（113 条）和 g8（7 条）。锁定候选在新数据上的结果如下。

| 新外部指标 | 网页 B | 第五轮 | 第六轮 | 第七轮间期多任务 |
| --- | ---: | ---: | ---: | ---: |
| 准确率 | 70.83% | 78.33%（188/240） | 79.17%（190/240） | **81.25%（195/240）** |
| 合并 Macro-F1 | 68.63% | 77.93% | 78.93% | **81.00%** |
| 等权来源 Macro-F1 | 68.18% | 77.31% | 78.36% | **80.67%** |
| BBB 召回率 | 33.33% | 58.33% | 66.67% | 66.67% |
| BBB 精确率 | 80.00% | 81.40% | 76.92% | **85.11%** |
| BBB F1 | 47.06% | 67.96% | 71.43% | **74.77%** |
| 窦性组 F1 | 72.97% | 74.07% | 74.42% | **79.10%** |
| AVB F1 | 79.73% | 87.88% | **88.72%** | 87.88% |
| AFIB F1 | 74.75% | 81.82% | 81.13% | **82.24%** |
| RBBB-only 被识别为 BBB | 36.36%（16/44） | 63.64%（28/44） | 70.45%（31/44） | **72.73%（32/44）** |
| LBBB-only 被识别为 BBB | 25.00%（4/16） | 43.75%（7/16） | **56.25%（9/16）** | 50.00%（8/16） |

亚型统计按已标注的真实亚型，计算是否被最终四分类正确归入 BBB。本轮测试没有双标签记录，辅助头的亚型输出未作为独立应用类别评估。第七轮相对第六轮准确率提升 2.08 个百分点、Macro-F1 提升 2.07 个百分点，BBB 精确率提升 8.18 个百分点。RBBB-only 多识别 1 条，LBBB-only 少识别 1 条，BBB 总召回率持平。

Georgia 的 Macro-F1 为第五轮 73.41%、第六轮 72.18%、第七轮 77.62%。Chapman-Shaoxing 分别为 81.21%、84.53%、83.73%。第七轮相对第五轮在两个来源均提升，合并 Macro-F1 增益 3.07 个百分点，配对 95% 区间为 −0.54 至 +6.92 个百分点。相对第六轮配对区间为 −0.85 至 +5.08 个百分点。

四线程 CPU 预热后各入口实测 12 条原波形的延迟中位数分别为第五轮 45.88 ms、第六轮 48.22 ms、第七轮 44.23 ms，P95 分别为 54.06、54.39、60.35 ms。第五轮使用实际合并卷积权重的入口，第六、七轮使用卷积统计计算的等价入口。第七轮锁定权重文件大小为 84,069 字节。新队列各 12 条原波形推理和批量特征推理类别一致，最大分数偏差为 4.77×10⁻⁷。15 项 OpenECG 四分类、蒸馏、形态融合及亚型训练回归测试通过。

第七轮在新数据上获得最高的合并 Macro-F1 和准确率，且相对第五轮两个来源均改善。置信区间仍包含零，未满足预设全面替换条件，因此保留第五轮作为正式研究基线，第七轮作为性能点估计最高的实验候选，网页仍使用 B。第七轮权重、训练及验证指标、开发缓存、独立逐条预测、亚型来源和复现代码归档于 `artifacts/model_optimization/07-subtype-multitask.zip`，独立复验位于 `runtime/openecg_training/phase7_subtypes/results/`。

## 16. 第八轮掩码生成式蒸馏（MGD）

沿用第七轮开发集（880 条训练、380 条验证）和锁定的 interval_multitask 权重。原有 780 条教师特征通过学生缓存一致性检查，补算 480 条十二导联 ECGFounder 表示，按编号、标签核对所有 1,260 条记录。1024 维教师向量逐维标准化，只在训练集估计均值与标准差。

在单导联学生的特征通道上独立随机置零，生成器为线性层 → GELU → 线性层，隐藏层 128 维，输出 1024 维。用均方误差重建完整教师特征。此处掩码覆盖池化后的特征维度。四分类和亚型分支始终接收完整特征。测试时直接用第七轮推理类加载学生权重，省去教师和生成器。

- 第一组从 128 维节律表示重建，开放 rank-4 LoRA，学习率 0.0001。
- 第二组从 32 维分类共享表示重建，冻结 LoRA。
- 每组均训练无重建对照、无遮挡重建对照（权重 0.1）及 A–E 五个候选。A、B、C 掩码率为 20%、40%、60%，重建权重均为 0.1。D、E 掩码率均为 40%，权重为 0.3、0.5。
- 分类网络学习率 0.0003，生成器学习率 0.001，AdamW 权重衰减 0.001。损失为 0.9 × 四分类交叉熵 + 0.1 × 温度 3 的第七轮分数蒸馏损失 + 0.25 × BBB 亚型损失 + 加权重建误差。每批 48 条，分来源和类别均衡采样。掩码使用独立随机数流，固定种子 20261220。
- 每组训练 30 轮，按验证集等权 Macro-F1、最差来源 Macro-F1、RBBB 组检出率依次选择，同分取最早轮次及列表靠前的配置。两种接法各自的七个配置均在第 1 轮达到最佳，组内三个选择指标全部持平。两组等权 Macro-F1 分别为 89.61%、89.37%，第七轮为 89.40%。按顺序锁定第一组 A，验证结果无法区分五组掩码参数的优劣。

在备齐上轮输入的全新输出目录下复现，采样命令排除所有历史外部记录。

```powershell
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_georgia_sample --collection georgia --output-dir runtime/openecg_training/phase8_mgd/georgia --per-class 30 --seed 20261220 --start-group 8 --workers 16 --exclude-manifest runtime/openecg_training/phase2_avb/georgia/manifest.json --exclude-manifest runtime/openecg_training/phase5_domain/georgia/manifest.json --exclude-manifest runtime/openecg_training/phase6_morphology/georgia/manifest.json --exclude-manifest runtime/openecg_training/phase7_subtypes/georgia/manifest.json
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_georgia_sample --collection chapman_shaoxing --output-dir runtime/openecg_training/phase8_mgd/chapman --per-class 30 --seed 20261220 --start-group 1 --workers 16 --exclude-manifest runtime/openecg_training/phase3_afib/chapman/manifest.json --exclude-manifest runtime/openecg_training/phase5_domain/chapman/manifest.json --exclude-manifest runtime/openecg_training/phase6_morphology/chapman/manifest.json --exclude-manifest runtime/openecg_training/phase7_subtypes/chapman/manifest.json
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_mgd cache
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_mgd train
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_mgd shared
.\.venv-run\Scripts\python.exe -m ai_model.eval.openecg_mgd verify
```

Georgia 与 Chapman 各 120 条，按记录编号排除开发集，未核实患者级独立性。每来源抽 12 条复核模型载入后的波形推理，类别一致。

| 同批次指标 | 第七轮 | 继续微调对照 | 无掩码重建 | 第八轮 A |
|---|---:|---:|---:|---:|
| 正确数 | 202/240 | 206/240 | 206/240 | 206/240 |
| 准确率 | 84.17% | 85.83% | 85.83% | 85.83% |
| Macro-F1 | 84.20% | 85.85% | 85.85% | 85.85% |
| Georgia Macro-F1 | 78.43% | 80.90% | 80.90% | 80.90% |
| Chapman Macro-F1 | 89.93% | 90.80% | 90.80% | 90.80% |
| 模拟 12 dB 白噪声 Macro-F1 | 86.22% | 85.81% | 85.81% | 85.81% |

相较第七轮，A 的合并 Macro-F1 增加 1.65 个百分点，按类别分层的配对 bootstrap 95% 区间为 +0.39 至 +3.40 个百分点。房颤检出从 52 增至 55，AVB 从 51 增至 52，BBB 均为 45/60。A 与继续微调对照及无遮挡重建对照逐条分类完全相同，差值区间均为零。单次白噪声模拟也没有观察到额外收益。保留实验候选，现有证据支持继续微调的效果，无法归因于掩码。归档文件为 artifacts/model_optimization/08-mgd.zip。
