"""Scenario labels shared by the desktop console and the fixture runner."""

SCENARIOS = {
    "normal": ("正常保存", "web_success", 1, 1, "continue"),
    "no_request": ("页面显示成功，未给后端发请求", "web_false_success", 0, 0, "stop"),
    "rejected": ("页面显示成功，后端接收到请求，但业务拒绝", "web_false_success", 1, 0, "stop"),
    "rolled_back": ("页面显示成功，后端接收到请求，但写入失败", "web_false_success", 1, 0, "stop"),
    "missing_name": ("缺少 Name", "web_success", 0, 0, "pause"),
    "missing_message": ("缺少 Message", "web_success", 0, 0, "pause"),
    "response_lost": ("响应连接断开，后端已保存", "web_success", 1, 1, "continue"),
    "browser_closed": ("提交后关闭浏览器，后端已保存", "web_success", 1, 1, "continue"),
    "page_failed": ("网页显示失败，后端已保存", "web_success", 1, 1, "continue"),
    "page_rejected": ("网页显示失败，后端确认未保存", "web_success", 1, 0, "stop"),
    "pending": ("响应超时，后端结果待确认", "web_success", 1, 0, "pause"),
    "query_unavailable": ("结果查询接口暂时不可用", "web_success", 1, 0, "pause"),
    "records_conflict": ("提交日志与业务记录冲突", "web_success", 1, 0, "pause"),
}

RESULT_QUERY_SCENARIOS = {"query_unavailable", "records_conflict"}
POST_VERIFICATION = {"response_lost", "browser_closed", "page_failed", "page_rejected", "pending"} | RESULT_QUERY_SCENARIOS
