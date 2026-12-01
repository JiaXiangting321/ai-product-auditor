# 产品操作

先读 [README](../README.md)。下表入口用同一份发布源码运行，状态目录可通过 `state="$(mktemp -d)"` 创建。执行 `bash run.sh verify --out "$(mktemp -d)/receipt" --product` 可以自动重现本地操作记录，包括真实中断和浏览器点击。

| 项目 | 入口和紧接的操作 |
|---|---|
| P-TASK-01 | `bash run.sh registry --root "$state" import --rules src/data/competition-rules.jsonl`，随后 `registry --root "$state" status` |
| P-TASK-02 | 重复上一条导入，比较状态中的规则 ID 和版本 |
| P-TASK-03 | 导入包内 `evidence/product/mixed-rules.jsonl`，检查合法记录与异常行号 |
| P-TASK-04 | `bash run.sh registry --root "$state" build --rule R050@3.0 --config src/config.terra.json`，从状态找到任务 ID、产物和哈希 |
| P-TASK-05 | 使用 `registry --root "$state" build --config src/config.terra.json` 批量构建，逐项检查 `status` |
| P-TASK-06 | `bash run.sh registry --root "$state" errors`，按导入坏行和构建失败代码检查 |
| P-TASK-07 | 本机页面点 R041 两个重量框、R005 两个编号框。点击材料标签切换源页 |
| P-TASK-08 | 在同一结果展开“规则原文”，核对版本并打开对应的证据 |
| P-TASK-09 | `bash run.sh compare --baseline OLD_EVALUATION --candidate NEW_EVALUATION --out DIFF`，可用验收复跑的 `product/compare-*/evaluation.json` |
| P-TASK-10 | 合法构建可复跑复用；已报错的单项用 `registry --root "$state" retry --rule R050@3.0 --config src/config.terra.json`，再查原 ID |
| P-TASK-11 | 批量构建时中断一次，然后原样执行构建命令，比较任务 ID 与已完成产物 |
| P-TASK-12 | `bash run.sh registry --root "$state" export --out "$state/ledger.csv"`，在演示页下载预测/标注/评估，按任务 ID 查询 |
| P-TASK-13 | 在 README 运行 `release-demo` 的 `prepare` 和 `activate`。核对新推理的 `loaded-activated.json` |
| P-TASK-14 | 执行 `release-demo ... rollback`，核对 `loaded-rolled_back.json` 与初始哈希 |
| P-TASK-15 | 为 `evaluate --plugin all` 增加 `--config evidence/product/plugins.json`，核对禁用插件的调用数为 0 |
| P-TASK-16 | 停止和重启本机页面。比较任务目录、轨迹、建设状态、活动指针和插件配置，要求 ID 与版本不变 |

[逐项实操记录](../evidence/product/product-operations.csv) 来自解包前的发布树复跑。最终解包验收另有外部独立记录。现场双人评审尚待完成。
