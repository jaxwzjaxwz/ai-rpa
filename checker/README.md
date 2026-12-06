# 任务结果验证

`checker` 验证网页表单是否保存，以及 TXT、Word（DOCX/DOC）和 PDF 文件是否生成并符合预期。规则检查入口是 `checker.check()`。网页任务还可调用 `checker.verification.verify_web()`，同时取得规则检查和视觉语言模型（VLM）的判断。

## 网页提交

### 运行测试场景

按[项目安装说明](../README.md#安装与运行)配置 UFO 和运行环境，然后在仓库根目录运行。每次运行使用新的输出目录。

```powershell
python runner/run_live.py --case web_success --out runs/checker-success
python runner/run_live.py --case web_failure --out runs/checker-503
python runner/run_live.py --case web_false_success --out runs/checker-false-success
```

每轮的执行轨迹和后台证据归档在输出目录的 `raw/`。

### 调用统一验证接口

将 `config/model.local.example.json` 复制为 `runner/model.local.json`，填写百炼工作空间的 OpenAI 兼容 Base URL（`api_base`）、模型名（如 `qwen3-vl-plus`）和 API Key（`api_key`）。环境变量 `UFO_API_KEY` 和 `UFO_MODEL` 可覆盖对应值。配置文件和密钥由各部署环境单独管理。

下面以一次正常提交的归档为例。调用方可直接传入按时间排列的 PNG 截图及实际操作描述，也可复用 UFO 轨迹中的提交前后截图。

```python
import json
from pathlib import Path

from checker.multimodal_web import verify as inspect_submit
from checker.verification import verify_web

raw = Path("runs/checker-success/raw")
manifest = json.loads((raw / "manifest.json").read_text(encoding="utf-8-sig"))
step = inspect_submit(raw, include_business=False)["step"]
if step is None:
    raise ValueError("轨迹中未找到唯一的提交动作。")
image_paths = [step["before"]["screenshot"], step["after"]["screenshot"]]

result = verify_web(
    manifest["run_id"],
    raw,
    task="通过网页表单提交记录，确认这次提交的数据实际保存。",
    screenshots=[raw / path for path in image_paths if path],
    actions=["填写姓名和留言。", "点击 Submit。"],
)
print(result["checker_result"])
print(result["vlm_result"])
```

- `checker_result` 根据后端事件和保存记录返回 `status`、`evidence` 和 `checked_at`。
- `vlm_result` 根据任务、截图和操作描述返回 `success`、`failure` 或 `uncertain`，并附上 `reason` 和 `evidence`。证据不足时可返回 `uncertain`。调用和解析异常由调用方处理。

`multimodal_web.py` 提供 UFO 提交步骤和截图的关联，启用 `--local-ocr` 时需要 RapidOCR。`vlm_web.py` 负责千问评估。

### 如何对照独立真值

每轮用任务编号和提交字段回查实际保存结果，将得到的独立真值与两份判断并排记录。VLM 的输入只包含任务目标和可见操作证据。场景标签、Checker 判定和后端查询结果用于事后对照。

| 场景 | 预期提交响应 | 预期保存记录数 | 预期 Checker |
| --- | --- | --- | --- |
| 正常提交 | HTTP 200 | 1 | `completed` |
| HTTP 503 | HTTP 503 | 0 | `not_completed` |
| 假成功 | HTTP 200，页面显示成功 | 0 | `not_completed` |

上表列的是验收预期。运行命令后，在相应的 `--out` 目录查看实际结果。

- **提交响应**看 `raw/server_events.jsonl`，找到本次 `submission` 事件的 `http_status`。
- **保存记录数**看 `raw/accepted_submissions.jsonl` 中与本次提交字段匹配的记录条数。
- **Checker 判定**看 `check.json` 的 `status` 字段。

记录 VLM 的实际标签及理由。正常和假成功的页面可能显示相同提示，模型在两轮都返回 `uncertain` 时，应按证据不足记录。

## Word（DOCX/DOC）和 PDF

调用 `check(task_id, evidence_root)`。对于 `file_success` 和 `file_failure`，入口按 `destination` 的扩展名选择 TXT、DOCX、DOC 或 PDF 检查。Word 检查支持 `.docx` 和 `.doc`。检查 `.doc` 需要配置 antiword，提取 UTF-8 文本并归一化空白后进行包含匹配。缺少工具或无可提取文本时返回 `inconclusive`，文件解析失败时返回 `not_completed`。

```json
{
  "run_id": "document_run_001",
  "case": "file_success",
  "destination": "outputs/report.pdf",
  "expected_content": ["项目测试报告", "概述"],
  "expected_pages": 1
}
```

检查 DOCX 时，将 `destination` 改为 `outputs/report.docx`，并省略 `expected_pages`。`expected_content` 由调用方提供，必须是非空字符串列表。DOCX 的检查范围是正文段落，每项内容须与一个段落精确匹配。PDF 使用文本层中可提取的文字，归一化空白后进行包含匹配。指定 `expected_pages` 时检查页数。PDF 加密或没有可提取文本时返回 `inconclusive`。

文件缺失、空文件、损坏、缺少预期内容、PDF 页数不符返回 not_completed；输入或依赖问题返回 error。返回证据包含 SHA-256、大小、实际格式、缺失内容、DOCX 正文段落数或 PDF 页数。请使用每次独立目录和本次预期内容，避免把旧文件当作本次成果。文件权限等外层读取异常返回 error。

## TXT 文件任务

从 `checker` 导入 `check`，调用 `check(task_id, evidence_root)`。入口读取 `manifest.json` 的 `case` 选择检查器。下例配置了一个 TXT 保存任务。

```json
{
  "run_id": "file_run_001",
  "case": "file_success",
  "destination": "outputs/result.txt",
  "token": "UFO-file_run_001",
  "expected": "success"
}
```

`case` 支持 `file_success` 和 `file_failure`。`destination` 可以是绝对路径，也可以是相对于 `evidence_root` 的路径。移动运行归档后，需要将原来的绝对路径更新到新位置。

按 token 比较文本，仅忽略文件末尾的回车和换行，不忽略空格。支持 UTF-8（含 BOM）、带 BOM 的 UTF-16、GB18030。无 BOM 时优先 UTF-8，不支持自动猜测无 BOM 的 UTF-16。返回证据包含实际路径、存在情况、字节数、SHA-256、解码编码及内容匹配结果。

文件不存在、不是普通文件或内容不符返回 not_completed；无法按支持的编码解码返回 inconclusive；配置不符、读取权限等异常返回 error。文件缺失不证明 UFO 尝试过保存或识别错误。expected=failure 不会反转实际结论。应使用每次独立目录和唯一 token，已有文件不能独立证明本次 GUI 操作发生过。

TXT 检查以 `destination` 指定的目标文件为准。直接调用 `checker.txt_file.check()` 时使用 `.txt` 文件。统一入口也支持 DOCX、DOC 和 PDF。

## 规则检查接口

从包含 `checker/` 的项目根目录运行 Python：

```python
from checker import check

result = check(task_id, evidence_root)
print(result)
```

`task_id` 必须等于 `manifest.json` 的 `run_id`，不是 `case`，也不是 UFO 的 `baseline_...` 名称。`evidence_root` 直接指向本次运行目录，不是所有运行的父目录。

## 网页输入文件

- `manifest.json`：必需，包含 `run_id`、`case`、`route`、`name`、`message`。case 支持既有的 `web_success`、`web_failure`、`web_false_success`。
- `server_events.jsonl`：每行一个事件对象；按 `event=submission`、route 和完整 fields 精确匹配。
- `accepted_submissions.jsonl`：每行一个保存的字段对象，按完整 name/message 字典匹配。没有保存记录的运行可能没有该文件，也可能留下空文件。
- `browser-outcome.json`：可选的页面结果证据。假成功场景可以结合成功页面和后端日志，识别表单没有发送提交请求的情况。
- `result-query.json`：查询不可用或记录冲突场景的业务查询证据。直接调用 `checker.web_submit.check()` 时也可通过 `result_query` 参数传入查询结果。

配置缺失、格式损坏或编号不符返回 `error`。缺少匹配事件且缺乏进一步证据时返回 `inconclusive`。规则 Checker 在运行结束后读取归档证据。

## 返回

返回普通字典，包含 `status`、`evidence`、`checked_at`。时间是检查结束时的 UTC ISO 8601 时间，非提交时间。

| status | 意义 |
| --- | --- |
| completed | 匹配的后端接受事件和实际保存记录相互印证 |
| not_completed | 证据表明未接受或未发送提交，且无匹配保存记录 |
| inconclusive | 缺少证据、业务查询不可用，或提交事件与保存记录冲突 |
| error | 检查输入或读取异常，不能作为任务失败结论 |

`evidence` 包含任务编号、预期字段、判定原因和文件存在情况。每个匹配事件或保存记录都附有相对于 `evidence_root` 的路径、从 1 开始计数的行号和原始记录。存在多条匹配记录时会全部列出。

`persisted` 和 `ui_claims_saved` 是可选的事件字段。完成判断需要结合提交事件和保存记录。调用方可将 Checker 的实际结果与任务的 `expected` 比较，判断场景是否符合预期。

## DOC 检查的 antiword 配置

优先使用环境变量 `ANTIWORD_EXE` 指定可执行文件完整路径，否则从 PATH 查找。Windows 请保留完整工具目录结构：`bin/antiword.exe` 与 `share/antiword/UTF-8.txt`。检查器自动以可执行文件所在目录启动子进程，DOC 使用绝对路径；不会改变调用程序的工作目录。可用 `ANTIWORDHOME` 指定字符映射目录，必须包含 UTF-8.txt；部分旧 Windows 版本忽略此变量，因此优先使用上述标准目录结构。

```powershell
$env:ANTIWORD_EXE = '<antiword 安装目录>\bin\antiword.exe'
```

缺少工具、映射文件或启动失败、超时、映射配置错误返回 inconclusive。工具报告文档解析失败返回 not_completed；证据保留退出码和最多 4000 字符的标准错误，方便定位原因。此配置不影响 DOCX/PDF。
