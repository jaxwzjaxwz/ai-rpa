"""Windows demo console for the existing AI-RPA web runner."""

import json
import os
import re
import shutil
import subprocess
import sys
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
from uuid import uuid4

from PIL import Image, ImageTk

from run_live import TASK_STATUS, read_json, submission_counts
from query import related_attempts, search
from trajectory.make_viewer import write_viewer
from web_scenarios import SCENARIOS

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "runs" / "desktop-demo"
DEMO_TRACE_TASK = "20261201_150000_000001_web_anomaly_demo"
CASES = {
    "正常提交": ("normal", ("normal",)),
    "假成功页面": ("false-success", ("no_request", "rejected", "rolled_back")),
    "结果不确定": ("unavailable", ("missing_name", "missing_message",
                              "query_unavailable", "records_conflict")),
}
STATUS = {"completed": "已完成", "stopped": "已停止", "paused": "等待人工",
          "terminated": "已终止"}
CHECK = {"completed": "已核实保存", "not_completed": "未保存",
         "inconclusive": "证据不足", "error": "核验出错"}
COMMAND = {"continue-check": "重新核验", "confirm": "人工确认", "terminate": "终止执行"}


def history_sources(case_label):
    sources = {}
    case, _ = CASES[case_label]
    for path in sorted(OUTPUT.glob(f"*-live-{case}-*"), reverse=True):
        if not all((path / name).is_file() for name in ("decision.json", "verification.json")):
            continue
        stamp, _, key = path.name.partition("-live-")
        _, _, suffix = key.rpartition("-")
        try:
            scenario = read_json(path / "decision.json").get("scenario")
        except (OSError, ValueError):
            continue
        label = SCENARIOS[scenario][0] if scenario in SCENARIOS else case_label
        sources[f"{label} · {stamp} · {suffix}"] = path
    return sources


def new_output(mode, case):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return OUTPUT / f"{stamp}-{mode}-{case}-{uuid4().hex[:6]}"


def invoke(out, *args):
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    executable = Path(sys.executable)
    if executable.name.lower() == "pythonw.exe":
        executable = executable.with_name("python.exe")
    return subprocess.run(
        [str(executable), "-X", "utf8", str(ROOT / "runner" / "run_live.py"),
         "--out", str(out), *args],
        cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace",
        creationflags=flags,
    )


def tail_log(path, limit=96_000):
    try:
        with path.open("rb") as log:
            size = log.seek(0, os.SEEK_END)
            log.seek(max(0, size - limit))
            content = log.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    if size > limit:
        content = "…仅显示最近日志…\n" + content.partition("\n")[2]
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", content).strip()


def create_window():
    local_tcl = Path(sys.prefix) / "tcl"
    try:
        if not (local_tcl / "tcl8.6" / "init.tcl").is_file():
            return tk.Tk()
    except tk.TclError:
        bundled = Path(sys.base_prefix) / "tcl"
        if not (bundled / "tcl8.6" / "init.tcl").is_file():
            raise
        for folder in ("tcl8.6", "tk8.6"):
            shutil.copytree(bundled / folder, local_tcl / folder, dirs_exist_ok=True)
    os.environ["TCL_LIBRARY"] = (local_tcl / "tcl8.6").as_posix()
    os.environ["TK_LIBRARY"] = (local_tcl / "tk8.6").as_posix()
    return tk.Tk()


class Demo:
    def __init__(self, window):
        self.window = window
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.stop_file = None
        self.out = None
        self.live_runs = {}
        self.decision = {}
        self.image = None
        self.image_path = None
        self.history_source = None
        self.log_text = ""
        window.title("AI-RPA 演示台")
        window.geometry("1120x740")
        window.minsize(900, 650)
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.configure(bg="#edf2f6")
        window.option_add("*Font", ("Microsoft YaHei UI", 10))
        style = ttk.Style(window)
        style.theme_use("clam")
        style.configure("TButton", padding=(12, 7))
        style.configure("TNotebook.Tab", padding=(15, 7))

        header = tk.Frame(window, bg="#142d40", padx=24, pady=17)
        header.pack(fill="x")
        tk.Label(header, text="AI-RPA 演示台", bg="#142d40", fg="white",
                 font=("Microsoft YaHei UI", 22, "bold")).pack(anchor="w")
        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        bar = ttk.Frame(body)
        bar.pack(fill="x")
        self.mode = tk.StringVar(value="历史回放")
        self.case = tk.StringVar(value=next(iter(CASES)))
        ttk.Label(bar, text="运行方式").pack(side="left")
        self.mode_select = ttk.Combobox(bar, textvariable=self.mode, state="readonly", width=17,
                                        values=("历史回放", "实时 UFO"))
        self.mode_select.pack(side="left", padx=(6, 20))
        self.case_bar = ttk.Frame(bar)
        self.case_bar.pack(side="left")
        ttk.Label(self.case_bar, text="案例").pack(side="left")
        self.case_select = ttk.Combobox(self.case_bar, textvariable=self.case, state="readonly", width=15,
                                        values=tuple(CASES))
        self.case_select.pack(side="left", padx=6)
        self.run_button = ttk.Button(self.case_bar, text="运行新样例", command=self.start_case)
        self.run_button.pack(side="left", padx=8)
        self.open_button = ttk.Button(bar, text="打开证据目录", command=self.open_folder)
        self.open_button.pack(side="right")
        self.trace_button = ttk.Button(bar, text="按编号查询轨迹", command=self.open_trajectory)
        self.trace_button.pack(side="right", padx=6)

        self.history_bar = ttk.Frame(body)
        self.scenario_bar = ttk.Frame(body)
        ttk.Label(self.scenario_bar, text="子场景").pack(side="left", padx=(0, 6))
        self.scenario_name = tk.StringVar()
        self.scenario_menu = ttk.Combobox(self.scenario_bar, textvariable=self.scenario_name, width=42,
                                         state="readonly")
        self.scenario_menu.pack(side="left")
        self.scenario_menu.bind("<<ComboboxSelected>>", lambda _event: self.load_live_case())
        ttk.Label(self.history_bar, text="回放来源").pack(side="left", padx=(0, 6))
        self.history_choice = tk.StringVar()
        self.history_menu = ttk.Combobox(self.history_bar, textvariable=self.history_choice,
                                        state="readonly", width=65)
        self.history_menu.pack(side="left", fill="x", expand=True)
        self.history_menu.bind("<<ComboboxSelected>>", lambda _event: self.load_history())
        self.mode_select.bind("<<ComboboxSelected>>", lambda _event: self.switch_mode())
        self.case_select.bind("<<ComboboxSelected>>", lambda _event: self.select_case())

        self.banner = tk.StringVar()
        self.banner_label = ttk.Label(body, textvariable=self.banner, padding=(0, 12))
        self.banner_label.pack(fill="x")
        area = ttk.Panedwindow(body, orient="horizontal")
        area.pack(fill="both", expand=True)
        result = ttk.Frame(area, padding=10)
        evidence = ttk.Frame(area, padding=8)
        area.add(result, weight=1)
        area.add(evidence, weight=2)

        self.fields = {}
        for key in ("任务编号", "网页反馈", "任务状态", "Checker", "HTTP", "持久化记录", "POST 次数",
                    "拦截重复次数", "完成凭据"):
            row = ttk.Frame(result)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=key, width=12).pack(side="left", anchor="n")
            value = tk.StringVar(value="—")
            self.fields[key] = value
            ttk.Label(row, textvariable=value, wraplength=230).pack(side="left", anchor="w")
        self.human_panel = ttk.Frame(result)
        ttk.Separator(self.human_panel).pack(fill="x", pady=13)
        self.intervention = ttk.Button(self.human_panel, text="终止执行")
        self.intervention.pack(fill="x", pady=3)
        self.pause_dialog = None

        self.tabs = ttk.Notebook(evidence)
        self.tabs.pack(fill="both", expand=True)
        picture = ttk.Frame(self.tabs)
        self.backend_tab = ttk.Frame(self.tabs)
        details = ttk.Frame(self.tabs)
        self.log_tab = details
        self.tabs.add(picture, text="提交后截图")
        self.tabs.add(self.backend_tab, text="后端核验证据")
        self.tabs.add(details, text="运行日志")
        self.backend_text = tk.Text(self.backend_tab, wrap="word", relief="flat", padx=12, pady=12,
                                    font=("Microsoft YaHei UI", 10), state="disabled")
        backend_scroll = ttk.Scrollbar(self.backend_tab, command=self.backend_text.yview)
        self.backend_text.configure(yscrollcommand=backend_scroll.set)
        backend_scroll.pack(side="right", fill="y")
        self.backend_text.pack(fill="both", expand=True)
        self.full_image = ttk.Button(picture, text="放大查看原图", command=self.view_original,
                                     state="disabled")
        self.full_image.pack(anchor="e")
        self.picture = ttk.Label(picture, text="暂无截图", anchor="center")
        self.picture.pack(fill="both", expand=True)
        self.picture.bind("<Double-Button-1>", lambda _event: self.view_original())
        self.details = tk.Text(details, wrap="word", relief="flat", padx=12, pady=12,
                               font=("Microsoft YaHei UI", 10), state="disabled")
        scroll = ttk.Scrollbar(details, command=self.details.yview)
        self.details.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.details.pack(fill="both", expand=True)
        self.switch_mode()

    def switch_mode(self):
        if self.mode.get() == "历史回放":
            self.scenario_bar.pack_forget()
            self.run_button.pack_forget()
            self.human_panel.pack_forget()
            self.history_bar.pack(fill="x", pady=(8, 0), before=self.banner_label)
            self.filter_history()
            return
        self.history_bar.pack_forget()
        self.scenario_bar.pack(fill="x", pady=(8, 0), before=self.banner_label)
        self.run_button.pack(side="left", padx=8)
        self.human_panel.pack(fill="x")
        self.select_case()

    def select_case(self):
        if self.mode.get() == "历史回放":
            self.filter_history()
        else:
            self.scenario_options = {SCENARIOS[key][0]: key for key in CASES[self.case.get()][1]}
            self.scenario_menu.configure(values=tuple(self.scenario_options))
            if self.scenario_name.get() not in self.scenario_options:
                self.scenario_name.set(next(iter(self.scenario_options)))
            self.load_live_case()

    def load_live_case(self):
        case = self.case.get()
        scenario = self.scenario_options[self.scenario_name.get()]
        self.out = self.live_runs.get(scenario)
        if self.out is None:
            submitted_retries = set()
            for path in history_sources(case).values():
                try:
                    decision = read_json(path / "decision.json")
                    if decision.get("retry_of") and decision.get("submission_counts", {}).get("submissions"):
                        submitted_retries.add(decision["retry_of"])
                    if decision.get("scenario") != scenario:
                        continue
                    if decision["next_action"] == "pause" and decision["task_id"] not in submitted_retries:
                        self.out = self.live_runs[scenario] = path
                        break
                except (OSError, ValueError, KeyError):
                    continue
        self.history_source = None
        self.load_result()
        self.prompt_for_pause()

    def filter_history(self):
        if self.mode.get() != "历史回放":
            return
        self.history_sources = history_sources(self.case.get())
        self.history_menu.configure(values=tuple(self.history_sources))
        if self.history_choice.get() not in self.history_sources:
            self.history_choice.set(next(iter(self.history_sources), ""))
        self.load_history()

    def load_history(self):
        self.history_source = self.history_choice.get()
        self.out = self.history_sources.get(self.history_source)
        self.load_result()
        if self.out is None:
            self.banner.set(f"暂无「{self.case.get()}」记录。实时运行结束后会出现在这里。")

    def load_result(self):
        self.clear_result()
        self.banner.set("")
        if self.out and (self.out / "decision.json").is_file():
            try:
                self.refresh()
            except (OSError, ValueError, KeyError) as exc:
                self.banner.set(f"无法读取运行结果 · {exc}")
        self.update_controls()

    def close(self):
        if self.future is not None:
            messagebox.showinfo("任务执行中", "请等待当前操作结束。")
            return
        self.worker.shutdown()
        self.window.destroy()

    def evidence_folder(self):
        if self.mode.get() == "历史回放":
            return self.history_sources.get(self.history_choice.get())
        return self.out

    def open_folder(self):
        path = self.evidence_folder()
        if path and path.is_dir():
            os.startfile(path)

    def open_trajectory(self):
        task_id = simpledialog.askstring("按编号查询轨迹", "输入完整任务编号或其中一部分",
                                         initialvalue=self.decision.get("task_id") or DEMO_TRACE_TASK,
                                         parent=self.window)
        if not task_id or not task_id.strip():
            return
        roots = (OUTPUT, OUTPUT.parent, ROOT / "examples")
        hits = search(task_id.strip(), roots)
        if len(hits) != 1:
            messagebox.showinfo("查询轨迹", "没有匹配的轨迹。" if not hits else
                                "找到多条轨迹，请输入完整任务编号。", parent=self.window)
            return
        trajectory_path, trajectory = hits[0]
        try:
            views = OUTPUT.parent / "trajectory-views"
            views.mkdir(parents=True, exist_ok=True)
            viewer = views / f"{uuid4().hex}.html"
            write_viewer(trajectory_path, viewer, trajectory=trajectory,
                         attempts=related_attempts(trajectory_path, trajectory, roots))
            os.startfile(viewer)
        except (OSError, ValueError, KeyError) as exc:
            messagebox.showerror("查询轨迹", str(exc), parent=self.window)

    def update_controls(self):
        busy = self.future is not None
        self.trace_button.configure(state="disabled" if busy else "normal")
        action = self.decision.get("next_action")
        self.run_button.configure(state="disabled" if busy else "normal")
        can_stop = busy and self.stop_file is not None and not self.stop_file.exists()
        for selector in (self.mode_select, self.case_select, self.scenario_menu):
            selector.configure(state="disabled" if busy else "readonly")
        replay = self.mode.get() == "历史回放"
        self.history_menu.configure(
            state="readonly" if replay and not busy and self.history_sources else "disabled")
        evidence = self.evidence_folder()
        self.open_button.configure(state="normal" if evidence and evidence.is_dir() else "disabled")
        waiting = not busy and action == "pause"
        if not replay and (waiting or can_stop):
            self.intervention.configure(text="处理暂停任务" if waiting else "终止执行",
                                        command=self.prompt_for_pause if waiting else self.terminate)
            self.human_panel.pack(fill="x")
        else:
            self.human_panel.pack_forget()

    def clear_result(self):
        self.decision = {}
        self.backend_evidence = {}
        for field in self.fields.values():
            field.set("—")
        self.set_details("")
        self.show_backend_evidence({})
        self.picture.configure(image="", text="暂无截图")
        self.image = None
        self.image_path = None
        self.full_image.configure(state="disabled")

    def start_case(self, corrected_value=None, *, resume=False):
        case, _ = CASES[self.case.get()]
        scenario = self.scenario_options[self.scenario_name.get()]
        args = ["--case", SCENARIOS[scenario][1], "--scenario", scenario]
        if resume:
            args.append(f"--retry-of={self.decision['task_id']}")
            if corrected_value is not None:
                args.append(f"--{self.decision['missing_field']}={corrected_value}")
        self.out = self.live_runs[scenario] = new_output("live", case)
        self.clear_result()
        self.stop_file = self.out.with_suffix(".stop")
        self.stop_file.parent.mkdir(parents=True, exist_ok=True)
        self.start_work(f"{self.mode.get()} 执行中 · {self.case.get()}",
                        invoke, self.out, *args, "--scoped", "hybrid", "--stop-file", str(self.stop_file))

    def terminate(self):
        try:
            self.stop_file.touch()
        except OSError as exc:
            messagebox.showerror("终止任务", str(exc))
            return
        self.banner.set("正在停止执行并归档现有证据…")
        self.update_controls()

    def prompt_for_pause(self):
        if (self.future is not None or self.mode.get() == "历史回放"
                or self.decision.get("next_action") != "pause" or self.pause_dialog is not None):
            return
        dialog = self.pause_dialog = tk.Toplevel(self.window)
        dialog.title("提交结果待核验")
        dialog.transient(self.window)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=20)
        body.pack(fill="both", expand=True)
        simulated = (self.out / "ground_truth.json").is_file()
        missing = self.decision.get("missing_field")
        control_issue = self.decision.get("control_issue")
        scenario = self.decision.get("scenario")
        query = self.backend_evidence.get("result_query") or {}
        query_status = query.get("http_status")
        query_case = scenario in {"query_unavailable", "records_conflict"}
        conflicting = scenario == "records_conflict" and query_status == 200
        explanation = (
            f"必填项 {missing.title()} 为空。浏览器拦截了提交，后端收到 0 次 POST。"
            if missing else
            f"无法唯一确认控件 {control_issue}。请检查并修正界面后再执行。后端收到 0 次 POST。"
            if control_issue else
            "这是缺证演示。浏览器已发送提交并收到返回页面，首次核验被刻意屏蔽了后端保存流水。"
            "网页上的成功提示仅代表页面反馈，任务尚未确认完成。"
            if simulated else
            "已匹配到本次 POST，但结果查询失败，暂时无法确认是否保存。"
            if query_case and query_status != 200 else
            "提交日志与业务查询结果不一致，请核对下方两份证据。"
            if conflicting else
            "系统缺少能证明本次提交结果的证据，已经暂停。核验器返回："
            f"\n{self.decision.get('reason', '证据不足')}"
        )
        ttk.Label(body, text=explanation, wraplength=440, justify="left").pack(anchor="w")
        if query_case:
            ttk.Label(body, text=f"任务编号  {self.decision['task_id']}").pack(anchor="w", pady=(8, 0))
            if conflicting:
                evidence_row = ttk.Frame(body)
                evidence_row.pack(fill="x", pady=(8, 0))
                events = self.backend_evidence.get("submission_events", [])
                self.add_review_evidence(evidence_row, "提交日志", events)
                self.add_review_evidence(evidence_row, "业务查询响应", query)
            else:
                status_label = f"HTTP {query_status}" if query_status is not None else "无响应"
                error = (query.get("response") or {}).get("error")
                status_text = f"结果查询  {status_label}" + (f"  {error}" if error else "")
                ttk.Label(body, text=status_text, wraplength=440).pack(anchor="w")
        correction = tk.StringVar()
        if missing:
            ttk.Label(body, text=missing.title()).pack(anchor="w", pady=(8, 2))
            entry = ttk.Entry(body, textvariable=correction, width=48)
            entry.pack(fill="x", pady=(0, 14))
        elif not control_issue:
            guidance = ("继续执行会按原任务编号重新查询，不会再次提交。"
                        if scenario == "query_unavailable" else "重新核验只读取原提交的证据。")
            ttk.Label(body, text=guidance,
                      wraplength=440, justify="left").pack(anchor="w", pady=(8, 14))
        buttons = ttk.Frame(body)
        buttons.pack(fill="x")

        def close_dialog(command=None):
            self.pause_dialog = None
            dialog.destroy()
            if command:
                self.human(command)

        stop_label = "停止任务" if query_case else "终止执行"
        ttk.Button(buttons, text=stop_label, command=lambda: close_dialog("terminate")).pack(side="left")
        def retry_task():
            if missing:
                value = correction.get().strip()
                if value:
                    close_dialog()
                    self.start_case(corrected_value=value, resume=True)
            elif control_issue:
                close_dialog()
                self.start_case(resume=True)
            else:
                close_dialog("continue-check")

        retry_label = "补填后重新执行" if missing else ("修正界面后重新执行" if control_issue else "重新核验")
        if scenario == "query_unavailable":
            retry_label = "继续执行"
        retry = ttk.Button(buttons, text=retry_label,
                           command=retry_task, state="disabled" if missing else "normal")
        retry.pack(side="right")
        if missing:
            correction.trace_add("write", lambda *_: retry.configure(
                state="normal" if correction.get().strip() else "disabled"))
        dialog.protocol("WM_DELETE_WINDOW", close_dialog)
        dialog.wait_visibility()
        dialog.grab_set()
        (entry if missing else retry).focus_set()

    def add_review_evidence(self, parent, title, record):
        panel = ttk.LabelFrame(parent, text=title, padding=8)
        panel.pack(side="left", fill="both", expand=True, padx=(0, 6))
        text = tk.Text(panel, width=37, height=12, wrap="word")
        scrollbar = ttk.Scrollbar(panel, command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        text.insert("1.0", json.dumps(record, ensure_ascii=False, indent=2))
        text.configure(state="disabled")
        scrollbar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)

    def human(self, command):
        self.start_work(f"正在处理 · {COMMAND[command]}", invoke, self.out,
                        "--task-id", self.decision["task_id"], "--human", command)

    def start_work(self, label, fn, *args):
        self.banner.set(label)
        self.future = self.worker.submit(fn, *args)
        self.update_controls()
        self.window.after(100, self.poll)

    def poll(self):
        if not self.future.done():
            self.show_logs()
            self.window.after(400, self.poll)
            return
        future, self.future = self.future, None
        try:
            process = future.result()
            if process and process.returncode and (
                    self.stop_file is None or not (self.out / "decision.json").is_file()):
                raise RuntimeError((process.stderr or process.stdout or "运行失败")[-1800:])
            self.refresh()
            if process and process.returncode and not self.banner.get():
                self.banner.set(f"{self.mode.get()} · 运行已结束，场景校验未通过")
        except (OSError, ValueError, RuntimeError, KeyError) as exc:
            self.banner.set("本次操作未能完成。")
            self.show_logs()
            messagebox.showerror("演示台", str(exc))
        finally:
            if self.stop_file is not None:
                self.stop_file.unlink(missing_ok=True)
                self.stop_file = None
            self.update_controls()
        if not (self.pause_dialog or self.banner.get() == "本次操作未能完成。"):
            self.prompt_for_pause()

    def set_details(self, value):
        if value == self.log_text:
            return
        self.log_text = value
        top, bottom = self.details.yview()
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", value)
        self.details.configure(state="disabled")
        if bottom >= 0.99:
            self.details.see("end")
        else:
            self.details.yview_moveto(top)

    def show_logs(self, events=()):
        if self.out is None:
            return
        stdout = tail_log(self.out / "runner.stdout.log")
        console = self.out / "raw" / "console.log"
        if self.stop_file is not None and not console.is_file():
            source = re.search(r"^Run artifacts:[ \t]*(.+)$", stdout, re.MULTILINE)
            if source:
                console = Path(source.group(1).strip()) / "console.log"
        sources = [("UFO 执行日志", tail_log(console)), ("Runner", stdout),
                   ("Runner 错误", tail_log(self.out / "runner.stderr.log"))]
        blocks = [f"[{name}]\n{content}" for name, content in sources if content]
        if events:
            blocks.append("[任务事件]\n" + "\n".join(events))
        self.set_details("\n\n".join(blocks) or "等待执行日志…")

    def view_original(self):
        if not self.image_path:
            return
        viewer = tk.Toplevel(self.window)
        viewer.title("提交后截图 · 原始像素")
        viewer.geometry(f"{min(1300, viewer.winfo_screenwidth() - 100)}x"
                        f"{min(880, viewer.winfo_screenheight() - 140)}")
        with Image.open(self.image_path) as original:
            viewer.photo = ImageTk.PhotoImage(original)
        canvas = tk.Canvas(viewer, bg="#152736", highlightthickness=0)
        vertical = ttk.Scrollbar(viewer, orient="vertical", command=canvas.yview)
        horizontal = ttk.Scrollbar(viewer, orient="horizontal", command=canvas.xview)
        canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.pack(side="right", fill="y")
        horizontal.pack(side="bottom", fill="x")
        canvas.pack(fill="both", expand=True)
        canvas.create_image(0, 0, anchor="nw", image=viewer.photo)
        canvas.configure(scrollregion=canvas.bbox("all"))
        canvas.bind("<MouseWheel>", lambda event: canvas.yview_scroll(-event.delta // 120, "units"))
        canvas.bind("<ButtonPress-1>", lambda event: canvas.scan_mark(event.x, event.y))
        canvas.bind("<B1-Motion>", lambda event: canvas.scan_dragto(event.x, event.y, gain=1))

    def refresh(self):
        decision = self.decision = read_json(self.out / "decision.json")
        verification = read_json(self.out / "verification.json")
        history = decision.get("human_history", [])
        latest = history[-1] if history else {}
        verification_now = next((entry["verification"] for entry in reversed(history)
                                 if "verification" in entry), verification)
        check = verification_now.get("business_evidence") or read_json(self.out / "check.json")
        backend = check.get("evidence", {})
        self.backend_evidence = backend
        posts = backend.get("submission_events", [])
        status = decision.get("status", TASK_STATUS[decision["next_action"]])
        counts = decision.get("submission_counts") or submission_counts(self.out / "raw")
        claims = {item["claim"] for item in verification.get("interface_evidence", [])}
        browser = backend.get("browser_outcome", {})
        if not claims and (browser.get("heading") == "Submission successful"
                           or any(item["record"].get("ui_claims_saved") for item in posts)):
            claims.add("success")
        page_message = {
            frozenset({"success"}): "网页提示成功",
            frozenset({"failure"}): "网页提示失败",
            frozenset({"success", "failure"}): "页面反馈冲突",
        }.get(frozenset(claims), "未识别")
        if status == "paused" and claims == {"success"}:
            page_message = "网页提示成功，保存结果待核验"
        if decision.get("missing_field"):
            page_message = f"浏览器拦截：{decision['missing_field'].title()} 未填写"
        elif not claims and browser.get("heading") == "Submission failed":
            page_message = "网页提示失败"
        values = {
            "任务编号": decision["task_id"], "网页反馈": page_message, "任务状态": STATUS[status],
            "Checker": CHECK.get(decision["check_status"], decision["check_status"]),
            "HTTP": "、".join(str(item["record"]["http_status"] or "无响应") for item in posts) or "—",
            "持久化记录": ("证据未提供" if check.get("status") == "inconclusive"
                           and not backend.get("files_present", {}).get("accepted_submissions.jsonl")
                           else len(backend.get("saved_records", []))),
            "POST 次数": counts["submissions"], "拦截重复次数": counts["duplicates_blocked"],
            "完成凭据": decision.get("completion_record") or "—",
        }
        for name, value in values.items():
            self.fields[name].set(value)
        self.banner.set("")
        self.show_backend_evidence(check)
        if status == "stopped" and claims == {"success"} and check.get("status") == "not_completed":
            self.tabs.select(self.backend_tab)
        elif status == "paused" and backend.get("result_query"):
            self.tabs.select(self.backend_tab)
        elif status == "stopped" and counts["submissions"] == 0:
            self.tabs.select(self.log_tab)
        lines = [decision["reason"]]
        if decision.get("scenario") in SCENARIOS:
            lines.insert(0, f"子场景  {SCENARIOS[decision['scenario']][0]}")
        if decision.get("retry_of"):
            lines.append(f"补填来源任务  {decision['retry_of']}")
        if self.history_source:
            lines.insert(0, f"回放来源  {self.history_source}")
        model_times = []
        for audit in sorted((self.out / "raw" / "scoped_requests").glob("request-*.json")):
            try:
                seconds = read_json(audit).get("model_elapsed_seconds")
            except (OSError, ValueError):
                continue
            if seconds is not None:
                model_times.append(seconds)
        if model_times:
            times = " / ".join(f"{seconds:.1f}" for seconds in model_times)
            lines.append(f"模型请求（秒）  {times}\n合计 {sum(model_times):.1f} 秒")
        for item in verification.get("interface_evidence", []):
            text = " / ".join(dict.fromkeys(obs["text"] for obs in item["observations"]))
            lines.append(f"页面显示  {text}")
        for item in history:
            before, after = item["archive_counts_before"], item["archive_counts_after"]
            lines.append(f'{item["timestamp"]}  {COMMAND[item["command"]]}\n'
                         f'{STATUS[TASK_STATUS[item["previous_action"]]]} → '
                         f'{STATUS[TASK_STATUS[item["next_action"]]]}  '
                         f'POST {before["submissions"]} → {after["submissions"]}')
        if latest:
            lines.append(f"完整人工记录  {self.out / 'decision.json'}")
        self.show_logs(lines)
        ref = ((verification.get("step") or {}).get("after") or {}).get("screenshot")
        path = self.out / "raw" / browser["screenshot"] if browser.get("screenshot") else (
            self.out / "raw" / ref if ref else None)
        if path and path.is_file():
            with Image.open(path) as screenshot:
                screenshot.thumbnail((690, 450), Image.Resampling.LANCZOS)
                self.image = ImageTk.PhotoImage(screenshot)
            self.image_path = path
            self.full_image.configure(state="normal")
            self.picture.configure(image=self.image, text="")
        else:
            self.picture.configure(image="", text="此次运行没有可关联的提交后截图")

    def show_backend_evidence(self, check):
        evidence = check.get("evidence", {})
        if not evidence:
            content = "暂无核验证据"
        else:
            events = evidence.get("submission_events", [])
            saved = evidence.get("saved_records", [])
            file_available = evidence.get("files_present", {}).get("accepted_submissions.jsonl")
            file_label = {True: "已提供", False: "未提供"}.get(file_available, "未知")
            lookup = evidence.get("result_query")
            saved_count = "结果查询未成功" if lookup and lookup.get("http_status") != 200 else f"{len(saved)} 条"
            lines = [
                f"Checker  {CHECK.get(check['status'], check['status'])}",
                f"核验时间  {check.get('checked_at', '—')}",
                f"匹配的提交事件  {len(events)} 条",
                f"匹配的保存记录  {saved_count}",
                f"保存记录文件  {file_label}",
            ]
            if evidence.get("expected_fields"):
                lines.extend(("", "用于匹配的字段",
                              json.dumps(evidence["expected_fields"], ensure_ascii=False, indent=2)))
            for entry in events + saved:
                lines.extend(("", f"{entry['path']} 第 {entry['line']} 行",
                              json.dumps(entry["record"], ensure_ascii=False, indent=2)))
            if lookup:
                lines.extend(("", "按任务编号查询业务结果",
                              json.dumps(lookup, ensure_ascii=False, indent=2)))
            if evidence.get("browser_outcome"):
                lines.extend(("", "browser-outcome.json",
                              json.dumps(evidence["browser_outcome"], ensure_ascii=False, indent=2)))
            content = "\n".join(lines)
        self.backend_text.configure(state="normal")
        self.backend_text.delete("1.0", "end")
        self.backend_text.insert("1.0", content)
        self.backend_text.configure(state="disabled")


if __name__ == "__main__":
    window = create_window()
    Demo(window)
    window.mainloop()
