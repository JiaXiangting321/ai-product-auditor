# AI 商品审核官 RC3

```bash
unzip 'AI商品审核官-RC3.zip'
cd 'AI商品审核官-RC3'
bash run.sh demo --port 8071
```

打开 [http://127.0.0.1:8071](http://127.0.0.1:8071)。演示用 Python 3.10 及以上，启动后点击 **查看审核回放**。本地回放无需模型密钥或外网。运行记录会标明归档模型响应、经人工复核的归档事实或合成对照。管理操作使用同一个 `run.sh`。

RC3 将冻结候选 006 的审核规则、提示和视觉模型配置一起打包。真实推理使用 `gpt-6.1-terra`，官方端点为 `https://api.openai.com/v1`，图像细节 `high`，推理强度 `none`，输出上限 `max_completion_tokens=10000`，超时 90 秒，启用本地缓存。配置见 [src/config.terra.json](src/config.terra.json)。构建命令省略 `--config` 时也会选用 Terra。Luna 对照配置为 `src/config.luna.json`。

候选 006 使用 Terra 从公开原图实跑，64/64 联合正确，Q=1.0000，80 次请求估算 $0.398924。同构建的 Luna 对照为 61/64，Q=0.9499。RC3 将实跑时的模型覆盖写入构建，重新用这 80 份原始响应逐例核对了结论、理由和证据。隐藏集和其余 61 例的决定性裁图待验。[真实运行清单](evidence/terra-64/manifest.json) · [评分](evidence/terra-64/independent-metric.json) · [RC3 回放验收](evidence/terra-64/receipt.json)

## 10 分钟复核

1. **R041 恰好 1%。** 从首页直接点回放。点击两条重量证据，核对两张源图。程序显示实际差值 7.5 g，允许差值为 750 g × 1% = 7.5 g。
2. **R005 主图与补图。** 在规则下拉框选择 R005，回放后两栏分别显示材料 ID、源页和编号。点击证据，核对两张裁图都能读出 QLAB-753826。
3. **R040 遮挡。** 在 R040 中选择“R040 遮挡”，回放后点击丙的证据。字段存在，数值仍未知，程序给出 `ambiguous / applicable`。接口、图片读取或响应格式故障另有执行错误状态，可在离线报告中查到相应测试。
4. **P‑TASK‑13 激活和回滚。** 在第二个终端执行下面四条命令。使用全新的临时状态，程序自动绑定示例候选和配套门槛凭证。每个 `loaded-*.json` 中的 `loaded_engine` 来自实际推理输出。
5. **评估与导出。** 页面顶部提供预测、标注、结论评估、证据评估和资源报告。结论评估的 `metrics` 有计划分母 `all`、联合正确 `correct`、执行错误 `error`、非法 `invalid` 和缺失 `missing`。证据评估用独立的小样例检查可匹配的文字与区域，其余引用会列为待人工复核。

```bash
demo_state="$(mktemp -d)/release"
bash run.sh release-demo --out "$demo_state" prepare
bash run.sh release-demo --out "$demo_state" activate
bash run.sh release-demo --out "$demo_state" rollback
```

三次输出依次是临时缺陷基线 `reject`、反馈候选 `pass` 和回滚后的基线 `reject`。对应实际运行哈希可在 `"$demo_state"/loaded-*.json` 与 `release-state.json` 核对。门槛报告在 `gate-positive.json` 和 `gate-negative.json`。如果目录已有状态，请另起一个新的临时目录。真人独立复跑仍待记录，见 [交接记录表](docs/P-TASK-13.md)。

## Linux 依赖

- 回放入口使用标准库。真实审核及坐标换算需 Pillow，依下方命令安装。已验收 Python 3.10.12。命令也需要 Bash。
- 全量验收与实际裁图使用 [Pillow 锁定文件](requirements-verify.txt)，另需 `openssl`、`tesseract`、英语 OCR 数据及可选的 Firefox。Ubuntu 可通过 `sudo apt-get install tesseract-ocr tesseract-ocr-eng openssl firefox` 安装系统依赖。无 OCR 时，R048 未验证的日期框回退到整页。打包好的 PNG 回放可直接看。
- PDF 页渲染需 [PyMuPDF 锁定文件](requirements-pdf.txt)。题包图片路径总是相对任务 JSONL 所在目录。提交包内样例均已附原图。独立运行新样例时，把任务、目标和材料放在自己的输入目录。
- 真实审核要求在运行 `infer` 或 `annotate` 的同一进程环境中同时配置 `OPENAI_API_KEY` 与 `OPENAI_BASE_URL`。使用 OpenAI 官方网关时显式设置 `OPENAI_BASE_URL=https://api.openai.com/v1`。程序没有隐式端点。缺少任一配置时停止发送，并在结果中记录配置错误。模型、单次输出限制、超时及图像清晰度来自构建配置。保留已有安全注入方式，或按下列方式在当前 Bash 会话静默输入密钥。不要在命令参数或配置文件中粘贴密钥。默认示例配置在 [src/config.terra.json](src/config.terra.json)。启动回放会清除真实 API 配置。

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements-verify.txt
# 如需处理 PDF
python3 -m pip install -r requirements-pdf.txt
```

仅在准备真实推理时运行以下配置。离线复验无需执行。

```bash
export OPENAI_BASE_URL=https://api.openai.com/v1
read -r -s -p 'OpenAI API key: ' OPENAI_API_KEY
printf '\n'
export OPENAI_API_KEY
```

## 从原图真实推理

在已配置凭据的 Bash 会话中，以下命令读取指定任务目录的图片，使用随包封存的 Terra 构建。每次真实运行会产生 API 用量。默认演示加载历史离线回放。

```bash
input=/path/to/inputs/audit_inputs.jsonl
out=$(mktemp -d)
bash run.sh infer --input "$input" --artifacts build --out "$out/predictions.jsonl"
```

## 五类比赛命令

下面五类命令沿用题包 1.3.1 协议。示例中 `infer` 和 `annotate` 经本机网关送入封存响应。用自己的模型时，从同一目录直接使用 `bash run.sh infer`、`bash run.sh annotate` 和相同参数。

```bash
trial="$(mktemp -d)"
mkdir -p "$trial/infer" "$trial/annotate"
bash run.sh build --rules src/data/competition-rules.jsonl --config src/config.terra.json --out "$trial/build"

python3 tools/mock_gateway.py --map demo/replay.json --events "$trial/infer/gateway.json" \
  infer --input demo/inputs/tasks.jsonl --artifacts "$trial/build" --out "$trial/infer/predictions.jsonl"

python3 tools/mock_gateway.py --map demo/replay.json --events "$trial/annotate/gateway.json" \
  annotate --input demo/annotation/tasks.jsonl --targets demo/annotation/targets.jsonl \
  --artifacts "$trial/build" --out "$trial/annotate/annotations.jsonl"

bash run.sh evaluate --plugin conclusion --inputs demo/inputs/tasks.jsonl \
  --outputs "$trial/infer/predictions.jsonl" --references demo/scoring/references.jsonl \
  --out "$trial/conclusion.json"

bash run.sh evaluate --plugin evidence --inputs demo/inputs/tasks.jsonl \
  --outputs "$trial/infer/predictions.jsonl" --references demo/scoring/references.jsonl \
  --out "$trial/evidence.json"

bash run.sh release-demo --out "$trial/feedback-demo" all
```

最后一条内部会实际调用 `bash run.sh iterate --base BASE --feedback PACKET --input INPUT --out CANDIDATE`。报告中三条反馈依次为 `accept`、`reject`、`defer`。其中接受的修复需要规则原文、绑定图像哈希的见证及可复现的决定性差异。自动采纳当前限于恢复有受支持编译口径的数值参数。普通未结构化教师建议会保留原文并进入暂缓。修复及保护集由独立评估进程读取，评估输入和公开参考答案不由推理进程载入。本包只附作者自建评分与独立演示复核参考。

## 60 条台账与完整复跑

```bash
receipt="$(mktemp -d)/receipt"
bash run.sh verify --out "$receipt" --product
```

去掉 `--product` 可跳过 Firefox 和 16 项产品操作。完整复跑会在新目录生成规则台账、62 个产物版本的哈希、独立评分、逐图裁图、浏览器检查和产品操作记录。逐项操作可从 [产品操作手册](docs/PRODUCT.md) 开始。真实运行、响应回放、合成对照和接口执行验证的界线见 [交付清单](docs/ACCEPTANCE.md)。

- 发布产物入口 [build/artifact_manifest.json](build/artifact_manifest.json)。B001 两版本 SOP 与建设 policy 在 [build/engine/sop-build-policy.json](build/engine/sop-build-policy.json)。
- 60 条规则的验收路径和运行台账在 [evidence/coverage.csv](evidence/coverage.csv)。原始规则文本、总则、补充口径随包。
- R043 与 R048 的原始模型响应在 [demo/f08-original](demo/f08-original)。本次证据定位复验在 [evidence/f08/review.json](evidence/f08/review.json)。
- 五类命令、协议校验和包文件范围见 [交付清单](docs/ACCEPTANCE.md)。`sha256sum -c SHA256SUMS` 可校验解包文件。

## 继承的六项对照与台账

- `bash run.sh ledger` 逐项检查 60 条台账的构建、轨迹、规则差异及历史评分引用。加 `R042` 等 ID 显示完整材料。现场用 `registry export` 可导出当前状态。发布台账另提供完整索引和独立评分范围。
- 进阶 R035 的追加标注目标位于 `demo/annotation/r035-target.jsonl`，用 `demo/inputs/tasks.jsonl` 的材料原图和相同回放映射运行。实际标注结果和可读裁图在 `evidence/rc2-probes/r035/`。
- 外部插件示例在 `tools/plugin_examples/`。将该目录复制到任意本机路径，在已有 evaluate 命令中加 `--registry PATH/registry.json --plugin local-fixture`。`entry` 为相对注册表的 `模块路径.py:函数`，参数是 `(inputs, outputs, references, context)`。可用 `--plugin all` 联跑。评估各有独立进程和序列化副本，输入改写记为 `plugin_input_mutation`。这项本机隔离适用于受信插件，系统级文件访问和网络隔离由评测环境设置。
- 如另持有原版学生包，可以用原版评分器复算包内 3 个公开目标的字段与 IoU，命令如下。公开参考文件只交给此评分进程。

```bash
student_pack=/your/path/O2_AI商品审核官_资料包
python3 "$student_pack/02_协议与评分/校验工具/validate_annotations.py" \
  --inputs "$student_pack/03_公开开发集/标注样例/inputs/tasks.jsonl" \
  --targets "$student_pack/03_公开开发集/标注样例/inputs/targets.jsonl" \
  --predictions demo/result/annotations.jsonl \
  --references "$student_pack/03_公开开发集/标注样例/references/annotation_gold.jsonl"
```

正式依赖和资料的来源见 [来源与许可](docs/来源与许可.md)。60 条台账中所谓规则定义差异仅统计 RC1 到 RC2 的逐规则定义行变化，历史人工编辑次数留为未知。
