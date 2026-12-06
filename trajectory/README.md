# 统一操作轨迹（v1.1）

在 v1.0 的“步骤 + 前后截图 + 结果”基础上，加入四类事件：**异常、验证、任务状态变化、人工决定**；并支持按任务编号查询。

## 字段

| 字段 | 说明 |
|---|---|
| `steps[]` | 操作步骤：动作、`pre_img`、`post_img`、`action_status`、`result_text`；每步可带 `anomaly_ids` 与 `verification` |
| `anomalies[]` | 异常：`id`、`type`、`step_id`、`at`、`severity`、`detail`、`resolved`、`resolution` |
| `verifications[]` | 验证：`step_id`、`at`、`passed`、`detail` |
| `status_history[]` | 状态变化：`from → to`、`reason`、`by`、`at` |
| `human_decisions[]` | 人工决定：`action`（retry/skip/abort/manual_fix/resume）、`reason`、`operator`、`outcome` |

## 异常类型（枚举）

`click_no_effect`、`element_not_found`、`verification_failed`、`timeout`、`app_crash`、`wrong_page`、`network_error`、`unknown`

## 数据来源：`annotations.jsonl`

UFO 原始日志里没有异常/人工决定，转换器会读运行目录下可选的 `annotations.jsonl`，一行一个事件：

```json
{"kind":"anomaly","id":"ANOM-1","type":"click_no_effect","step_id":3,"at":"...","severity":"high","detail":"点击后页面未变化"}
{"kind":"verification","step_id":3,"at":"...","passed":false,"detail":"post 与 pre 相同"}
{"kind":"status","at":"...","from":"running","to":"paused","reason":"检测到异常","by":"system"}
{"kind":"human_decision","id":"HD-1","at":"...","step_id":3,"action":"retry","reason":"确认未提交，决定重试","operator":"haonan","outcome":"resumed"}
{"kind":"anomaly_resolution","id":"ANOM-1","at":"...","resolution":"retry_succeeded"}
```

如果没有任何 `status` 事件，转换器会自动补一条“开始 → 结束”的状态历史。

## 查询

```powershell
python query.py --task-id 20261201_150000_000001
python query.py --task-id web_anomaly --step 3
python query.py --task-id web_anomaly --json
```

支持精确、前缀、包含三种匹配。

## 转换

```powershell
python trajectory/convert_ufo.py --run-dir inputs/web_anomaly_demo --out runs/web_anomaly_demo
```
