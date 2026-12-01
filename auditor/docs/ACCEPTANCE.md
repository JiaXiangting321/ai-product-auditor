# RC3 交付与验收清单

RC3 承接 RC2 ZIP，原文件 SHA-256 为 `9138a4cef24afbf22f14518511c9f3003372850ee38b284be96075add1fa39d0`。本次冻结构建与执行摘要见 [RELEASE.json](../RELEASE.json)。迭代演练只使用临时发布状态。所有模拟与归档回放无新增付费 API 调用。

| 交付项 | 包内路径 | 复验和结果范围 |
|---|---|---|
| 源码、依赖与五类入口 | `src/`、`run.sh`、`README.md`、`requirements-*.txt` | `bash run.sh verify --out NEW --product` 逐项执行建设、推理、标注、迭代、独立评估和 Firefox |
| 建设与增量 | `build/artifact_manifest.json`、`build/engine/sop-build-policy.json`、`evidence/rc2-probes/incremental.json` | 空目录重建 62 个版本，B001 长边 100/80 mm，R042 单动重建 1 项，真正共享依赖变化重建 62 项 |
| 60 条台账及正式推理路径 | `evidence/release-ledger/60条建设台账.csv`、`evidence/matrix/` | `bash run.sh ledger` 逐条读真构建和推理记录；137 个测试单元完成，19 条程序判定，41 条模拟接口验证 |
| 标注 | `demo/result/annotations.jsonl`、`evidence/public/`、`evidence/rc2-probes/r035/` | 原题包公开目标联合通过 3/3；新 R035 目标可读“保持干燥”，源页和裁图合法；正式 42 项待组织方 |
| 产品与导出 | `docs/PRODUCT.md`、`evidence/product/product-operations.csv`、`evidence/browser/` | 16 项本地操作通过，Firefox 10 次点选。独立真人交接与双评委体验另验 |
| 反馈、门槛与插件 | `evidence/feedback/`、`evidence/rc2-probes/`、`tools/plugin_examples/` | 正负门槛、持平激活、实际推理、回滚、外部注册与输入变更检测均有记录 |
| 资源和许可 | `demo/result/resource-report.json`、`docs/来源与许可.md` | 本次打包复验新增付费调用 0；运行依赖和分发内容分列 |

## 当前模型

RC3 将冻结候选 006 的审核规则、提示和视觉模型配置一起打包。真实推理使用 `gpt-6.1-terra`，官方端点为 `https://api.openai.com/v1`，图像细节 `high`，推理强度 `none`，输出上限 `max_completion_tokens=10000`，超时 90 秒，启用本地缓存。配置见 [src/config.terra.json](../src/config.terra.json)。构建命令省略 `--config` 时也会选用 Terra。Luna 对照配置为 `src/config.luna.json`。

候选 006 使用 Terra 从公开原图实跑，64/64 联合正确，Q=1.0000，80 次请求估算 $0.398924。同构建的 Luna 对照为 61/64，Q=0.9499。RC3 将实跑时的模型覆盖写入构建，重新用这 80 份原始响应逐例核对了结论、理由和证据。隐藏集和其余 61 例的决定性裁图待验。[真实运行清单](../evidence/terra-64/manifest.json) · [评分](../evidence/terra-64/independent-metric.json) · [RC3 回放验收](../evidence/terra-64/receipt.json)

## 历史与当前结果

- 历史首版 `luna-full-001` 真实模型结果为 24/28，Q=0.8875。历史进阶 36 例为 15/36，Q=0.4310。核心 28/28 和遮挡定位 IoU 0.6865 是离线回放，优先两图的遮挡编号真实 IoU 为 0.5643。
- F07 真实三例原始结果为 1/3。F07 34/34、F08 38/38 属于合成事实对照。
- F08 历史真实判断 2/2、完整事实 1/2、决定性裁图充分 0/2。RC2 回放保留 R043 第二页 DOC-99 漏读，完整首页仍可证明缺字段。R048 的原框改为唯一匹配的完整签发日期框。OCR 无法唯一确认时使用源页引用。
- 真实模型覆盖台账计有归档非缓存 HTTP 200 的规则 ID。历史业务错例、解析失败分别记录。没有把接口验证、合成事实、旧模型输出与真实评测合并成总体准确率。

## 复查入口

- [本地汇总](../evidence/summary.json) 与 [Linux 测试](../evidence/linux-tests.log)。最终 ZIP 的外部独立复验另随提交目录交付。
- [建设台账](../evidence/release-ledger/60条建设台账.csv) 的独立锚点为任务 ID、trace ID 或规则版本。可直接用 `bash run.sh ledger R042` 查看一行及实际记录。
- [F08 原框与结果](../evidence/f08/review.json)、[外部插件报告](../evidence/rc2-probes/plugin-reports.json)、[官方标注结果](../evidence/public/public-annotation-details.json)。
- [验收协议](../contest/02_协议与评分/执行与评分协议.md)、[现场评分](../contest/02_协议与评分/验收项目与评分细则.md)、[模型接入](../contest/02_协议与评分/容器与模型接入.md)。
