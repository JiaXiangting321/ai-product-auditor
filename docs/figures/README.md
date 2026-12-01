# 流程图源码与导出

本图采用白底、蓝灰与青绿色、分区编号和中英双语标签。它是当前实现的系统示意图，不是效果统计图，也不代表期刊投稿合规认证。

- `workflow.svg`：保留可编辑文字的矢量图，用于矢量编辑。
- `workflow.pdf`：嵌入TrueType字体、可选择文字的矢量PDF。
- `workflow.png`：600dpi高清图。
- `workflow_spec.json`：节点、连线和标签的结构化来源；修改流程时先更新此文件。
- `render.py`：Python / matplotlib绘图源码。
- `prepare_fonts.py`：下载并校验Noto Sans SC字体，生成常规与粗体TrueType文件。
- `layout_qa.json`、`source_preflight.json`、`qa_notes.json`：排版、源码与导出检查记录。

## 重新生成

以下命令从仓库根目录执行。已验证环境为Linux与Python 3.12，依赖固定在`requirements.txt`中，绘图环境与应用环境分开。

```bash
python3 -m venv /tmp/workflow-figure-env
/tmp/workflow-figure-env/bin/python -m pip install -r docs/figures/requirements.txt
/tmp/workflow-figure-env/bin/python docs/figures/prepare_fonts.py --out /tmp/project-figure-fonts
MPLCONFIGDIR=/tmp/workflow-mpl-cache /tmp/workflow-figure-env/bin/python docs/figures/render.py \
  --spec docs/figures/workflow_spec.json --out docs/figures --font-dir /tmp/project-figure-fonts
```

字体来自[Google Fonts的Noto Sans SC](https://github.com/google/fonts/tree/main/ofl/notosanssc)，下载脚本验证固定SHA256。字体文件不随本仓库分发，许可见该来源目录中的OFL说明。首次准备字体需要联网。

绘图宽度183mm，SVG文字保持可编辑，PDF嵌入Unicode映射字体。PNG用于高清导出；脚本另生成300dpi检查预览。静态预检中未导出TIFF的提示已记录，因为本次交付面向GitHub与项目说明。
