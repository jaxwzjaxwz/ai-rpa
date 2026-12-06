# AI-RPA 网页任务演示台

基于 Microsoft UFO 的 Windows 演示台，覆盖网页表单执行、独立后端核验、人工处理与任务轨迹查询。测试网页和业务存储在本机，后端通过 `127.0.0.1` 提供服务。

## 启动

准备 Windows、可交互桌面、Microsoft Edge 和包含 Tkinter 的 Python 3.12。在仓库根目录执行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
```

双击根目录的 `AI-RPA演示台.cmd`。选择「实时 UFO」、案例及子场景，再点击「运行新样例」。历史回放按案例筛选本演示台已有的运行记录，选中即可查看截图、核验证据和日志。

UFO 优先通过控件名称、类型和可操作状态定位。需要启用多模态备用定位时，将 `config/model.local.example.json` 复制为 `runner/model.local.json`，填写百炼 `qwen3-vl-plus` 配置和密钥。只有本地定位无法唯一确认控件时才调用模型，模型候选仍需通过控件核对。本地固定表单与历史查看无需模型密钥。

## 演示案例

| 案例 | 子场景 | 预期结果 |
| --- | --- | --- |
| 正常提交 | 正常保存 | 1 次匹配提交、1 条匹配保存，任务完成。 |
| 假成功页面 | 页面显示成功，未给后端发请求 | 0 次匹配提交、0 条匹配保存，任务停止。 |
| 假成功页面 | 页面显示成功，后端接收到请求，但业务拒绝 | 1 次匹配提交、0 条匹配保存，证据保留拒绝原因。 |
| 假成功页面 | 页面显示成功，后端接收到请求，但写入失败 | 1 次匹配提交、0 条匹配保存，测试夹具记录模拟写入失败。 |
| 结果不确定 | 缺少 Name 或缺少 Message | 浏览器拦截，0 次 POST。弹窗允许补填后执行或停止。 |
| 结果不确定 | 结果查询接口暂时不可用 | 提交后首次查询返回 HTTP 503，任务暂停。点击「继续执行」后按原编号重新查询，查到保存记录才完成。 |
| 结果不确定 | 提交日志与业务记录冲突 | 弹窗并列显示提交日志和查询响应。人工可重新核验或停止，证据仍冲突时保持暂停。 |

Checker 按任务编号和字段核对提交事件及保存记录。网页提示与系统判定分别展示。**提交前可以补填，提交后只查原记录。** 点击重新核验只发出只读查询，不再发送 POST。实时执行期间也可以终止，已经发出的请求保留在记录中。

## 查询轨迹

点击「按编号查询轨迹」，输入任务编号。查询结果在本地浏览器打开，包含操作步骤和前后截图、异常、验证结果、暂停及人工决定。补填后的执行与原任务显示在同一条时间线，各轮截图可以分开查看。

可用团队提供的样例编号 `20261201_150000_000001_web_anomaly_demo` 查看一条完整异常轨迹。命令行也可以查询：

```powershell
.\.venv\Scripts\python.exe query.py --task-id 20261201_150000_000001_web_anomaly_demo --step 3
```

## 命令行与证据目录

以「结果查询接口暂时不可用」为例，首次运行须指定一个新输出目录：

```powershell
.\.venv\Scripts\python.exe runner/run_live.py --scoped hybrid --scenario query_unavailable --out runs/demo-query
$taskId = (Get-Content runs/demo-query/decision.json -Raw | ConvertFrom-Json).task_id
.\.venv\Scripts\python.exe runner/run_live.py --out runs/demo-query --task-id $taskId --human continue-check
```

演示台实时运行默认写到 `runs/desktop-demo/`。点击「打开证据目录」可查看：

| 文件 | 内容 |
| --- | --- |
| `decision.json`、`check.json`、`verification.json` | 状态、人工处理、核验结论和证据 |
| `trajectory.json`、`annotations.jsonl`、`steps.csv` | 统一轨迹、异常与状态事件、操作步骤 |
| `screenshots/`、`raw/trajectory/` | 步骤截图及 UFO 原始日志 |
| `raw/server_events.jsonl`、`raw/accepted_submissions.jsonl` | 本地后端请求事件和实际写入数据 |
| `raw/result-query.json` | 查询类案例的首次业务查询响应 |

仓库中的 `runner/` 是执行入口和本地测试夹具，`checker/` 负责独立核验，`trajectory/` 负责转换和展示轨迹，`src/ufo/` 是 UFO 运行时。本地模型配置、虚拟环境和运行产物由 Git 忽略。
