# AI 商品审核官

**多模态事实抽取与规则审核系统 · Python / HTTP / JSONL / 受控版本发布**

面向商品包装、附签及证书材料，系统按照指定版本规则输出通过、驳回或不确定结论，并保留适用性、执行状态及原图证据。项目将模型事实抽取、程序规则、独立评估和版本回滚连接成可追溯流程。

规则范围包含 **60条进阶规则及基础规则双版本**；其中19条进阶规则有程序支持路径，41条保留通用模型判断。

[系统流程](#系统流程) · [快速演示](#快速演示) · [后端接口](#后端接口) · [评测与验收](#评测与验收) · [三分钟介绍](docs/INTERVIEW_3MIN.md)

## 系统流程

![AI商品审核官流程图：规则和运行配置先冻结为版本化产物，任务与原图经过契约、多模态材料理解和响应校验，按规则分派到程序或模型结果分支，校验证据，并通过反馈、独立评估和门槛管理发布与回滚。](docs/figures/workflow.png)

**图1｜审核、证据与受控发布。** a，规则、Prompt和依赖冻结为可验证构建；b，模型按规则返回结构化事实或判断，程序分派处理后校验结果与证据；c，反馈绑定基线和证据，候选通过独立评估及门槛后才能发布。HTTP和命令行复用同一Auditor，版本发布主要通过脚本完成。

下载：[高清PNG](docs/figures/workflow.png) · [矢量PDF](docs/figures/workflow.pdf) · [可编辑SVG](docs/figures/workflow.svg) · [绘图源码与说明](docs/figures/README.md)

## 快速演示

需要Python 3.10及以上和Bash。默认归档回放不需要模型密钥或外网：

```bash
bash auditor/run.sh demo --port 8071
```

打开 `http://127.0.0.1:8071`，选择案例并点击回放。页面展示模式、规则、审核结论、原图及局部证据。默认回放读取保存结果，不是当场调用模型。

完整依赖、实时模型配置和命令说明见[原始交付README](auditor/README.md)。

## 审核流程

1. **冻结构建。** 读取规则、Prompt及运行依赖，编译支持的参数，输出构建产物、manifest及哈希。此步骤不训练模型。
2. **校验输入。** 检查任务、规则版本、材料ID、页码、路径和实际加载构建。
3. **理解材料。** 多模态模型按规则返回结构化事实，或直接返回判断、理由和证据；程序校验响应结构。
4. **执行判定。** 支持规则由程序处理事实中的数值、单位、编号或日期；通用分支使用模型返回的判断，图中该分支不表示额外一次模型调用。
5. **输出证据。** 结果包含结论、适用性、执行状态、理由及原图证据，使用trace关联执行过程。
6. **独立评估。** 分别检查结论与证据，不能用结论正确代替来源正确。

### 输出的三个维度

| 字段 | 作用 |
| --- | --- |
| `label` | 审核结论，例如通过、驳回或不确定 |
| `applicability` | 指定规则对当前材料是否适用 |
| `execution_status` | 审核是否正常完成；区分执行异常与业务不确定 |

材料遮挡造成不可读时，保留unknown/unreadable语义。接口失败、缺文件或非法响应属于执行错误，不能直接当作业务驳回。

## 后端接口

后端使用Python标准库`ThreadingHTTPServer`，与命令行共用核心Auditor。服务绑定本机地址，任务来自预置输入，结果和trace以JSONL等文件保存。

| 接口 | 已实现能力 |
| --- | --- |
| `GET /api/tasks` | 查询预置任务、规则说明及实时/归档模式 |
| `POST /api/audit` | 根据任务ID执行审核或返回校验后的归档结果 |
| `GET /api/material` | 根据任务、材料ID和页码读取原图 |
| `GET /exports/{name}` | 在归档模式导出允许的结果文件 |

服务校验Host、Origin、请求类型与大小，材料访问限定在已加载任务内。当前未实现用户登录、RBAC、任务数据库、上传创建任务或异步任务队列；HTTP多线程不等于完整的异步任务系统。

## 三个演示案例

| 案例 | 关键问题 | 实现 |
| --- | --- | --- |
| R041 重量边界 | 恰好等于1%是否允许 | 742.5g与750g相差7.5g，等于750g的1%；程序按规则允许等号 |
| R005 跨图编号 | 字符串相同是否引用了正确材料 | 同时保留两张源图的材料ID、页码与区域 |
| R040 遮挡 | 不可读是否能推断为不存在 | 保留未知状态，根据规则返回不确定 |

模型负责识别事实，程序负责支持范围内的确定性比较。即使程序算术正确，识别错误仍会影响结论，因此需要原图证据回查。

## 反馈修复与发布回滚

反馈绑定基线构建，并附规则原文、图像身份和可重算见证，系统再决定accept、reject或defer。自动采纳限于已有编译口径支持的参数修复。

候选必须经过修复集、保护集和发布门槛。激活后检查实际`loaded_engine`、构建哈希与审核输出，回滚也核对实际执行结果。

以下示例在新临时目录执行，不修改冻结构建：

```bash
demo_state="$(mktemp -d)/release"
bash auditor/run.sh release-demo --out "$demo_state" prepare
bash auditor/run.sh release-demo --out "$demo_state" activate
bash auditor/run.sh release-demo --out "$demo_state" rollback
```

详细步骤见[发布与产品操作](auditor/docs/PRODUCT.md)。这些管理流程主要通过命令行和脚本实现，不作为已有Web管理接口宣传。

## 评测与验收

| 检查项 | 本机离线复验范围 |
| --- | ---: |
| 自动化测试 | 74项 |
| 执行覆盖 | 137条 |
| 演示结论评分 | 18条 |
| 数值及证据相关边界评分 | 72条 |
| 产品操作 | 16项 |
| 浏览器点击核对 | 10次 |

复验摘要见[validation/summary.json](validation/summary.json)。137条是执行覆盖，部分使用归档模型响应或合成事实，不是137条实时模型审核全对。历史公开64/64指结论与适用性联合成绩，不能作为本轮新实跑或隐藏集成绩；演示证据仍有70条待复核。

### 重新验收

先按[依赖说明](auditor/README.md#linux-依赖)安装复验环境，再使用全新输出目录：

```bash
receipt="$(mktemp -d)/auditor-receipt"
bash auditor/run.sh verify --out "$receipt" --product
```

完整产品检查需要浏览器等系统依赖；省略`--product`可执行不含产品操作的复验。该命令不能代替新的真实模型效果测试。

## 目录与代码阅读

| 位置 | 内容 |
| --- | --- |
| `auditor/src/app.py` | 构建、推理及共享Auditor |
| `auditor/src/server.py` | 本机HTTP服务与实时/归档模式 |
| `auditor/src/protocol/` | 输入输出契约 |
| `auditor/src/advanced_facts.py`、`field_validation.py` | 结构化事实与来源校验 |
| `auditor/src/numeric_rules.py`、`identity_rules.py`、`certificate_rules.py` | 程序规则 |
| `auditor/src/iteration.py`、`releases.py` | 反馈、候选、激活与回滚 |
| `auditor/build/` | 冻结规则与构建manifest |
| `auditor/demo/`、`auditor/evidence/` | 演示材料及历史记录 |
| `docs/` | 完整说明、三分钟介绍及流程图 |

## 冻结产物与资料范围

`auditor/`保留原始交付文件，仓库README与新增流程图位于外层，不修改原构建。核对冻结文件：

```bash
cd auditor
sha256sum -c SHA256SUMS
```

赛事规则、协议与示例材料的分发范围见[来源与许可](auditor/docs/来源与许可.md)。仓库当前为私有，整理和上传不授予这些资料新的开源许可。没有实现真实商品上架操作、MCP或多Agent能力。
