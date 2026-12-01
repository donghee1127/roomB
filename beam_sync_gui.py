"""
beam_sync_gui.py - beam_sync_main.py 의 GUI 버전 (노트북에서 실행)

  pip install paramiko pyserial
  python beam_sync_gui.py

- 포지셔너/DUT 통신 코드는 beam_sync_main.py 의 클래스를 그대로 재사용한다.
  (beam_sync_main.py, beam_sync_agent.py, module.py, ncr2.py 가 같은 폴더에 있어야 함)
- 동작 순서는 CLI 와 동일한 lock-step: 포지셔너 이동/도착 확인 -> 빔 지연 -> BEAM 적용 -> dwell
- [정지] 버튼 = CLI 의 Ctrl+C. 현재 대기를 끊고 DUT 전원 차단 + 포지셔너 0도 복귀 후 종료.
- 입력한 설정(비밀번호 제외)은 beam_sync_gui_settings.json 에 저장되어 다음 실행 때 복원된다.
"""
import csv
import json
import os
import queue
import socket
import threading
import time
import traceback
from datetime import datetime

import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import beam_sync_main as bsm

SETTINGS_PATH = os.path.join(bsm.HERE, "beam_sync_gui_settings.json")

DEFAULTS = dict(
    sequence=", ".join(f"{a:g}" for a in bsm.POS_SEQUENCE),
    beam_sign=str(bsm.BEAM_SIGN),
    beam_delay=f"{bsm.BEAM_DELAY_S:g}",
    dwell=f"{bsm.DWELL_S:g}",
    cycles="0",
    use_dut=True,
    dut_host=bsm.DUT_HOST,
    dut_user=bsm.DUT_USER,
    bias=f"0x{bsm.BIAS_VAL:02X}",
    gain=f"0x{bsm.GAIN_VAL:02X}",
    cal_sample=str(bsm.CAL_SAMPLE),
    use_pos=True,
    pos_transport=bsm.POS_TRANSPORT,
    pos_com=bsm.POS_COM,
    pos_baud=str(bsm.POS_BAUD),
    pos_host=bsm.POS_HOST,
    pos_port=str(bsm.POS_PORT),
    pos_axis=bsm.POS_AXIS,
    pos_speed=str(bsm.POS_SPEED),
    return_zero=bsm.POS_RETURN_ZERO,
)


# ==========================================================================
# 실행 로직 (작업 스레드에서 동작)
# ==========================================================================
class StopRequested(Exception):
    pass


class GuiPositioner(bsm.Positioner):
    """현재각을 읽을 때마다 GUI 로 알려준다."""

    def __init__(self, *args, on_angle=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.on_angle = on_angle

    def angle(self, axis):
        value = super().angle(axis)
        if self.on_angle:
            self.on_angle(value)
        return value


class GuiDutLink(bsm.DutLink):
    """콘솔 getpass 대신 GUI 에서 받은 비밀번호를 사용한다."""

    def connect(self):
        import paramiko
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            if self.password:
                # 비밀번호가 있으면 SSH 키를 건너뛰고 바로 비밀번호로 로그인
                self.client.connect(self.host, username=self.user, password=self.password, timeout=10,
                                    look_for_keys=False, allow_agent=False)
            else:
                try:
                    self.client.connect(self.host, username=self.user, timeout=10)
                except paramiko.AuthenticationException:
                    raise
                except paramiko.SSHException:
                    raise bsm.DutError("SSH 키 인증 불가 - DUT 비밀번호를 입력하세요")
        except paramiko.AuthenticationException:
            raise bsm.DutError("SSH 로그인 실패 (비밀번호 확인)")
        except (paramiko.SSHException, OSError) as e:
            raise bsm.DutError(f"SSH 연결 실패: {e} (파이 전원/Wi-Fi 연결/IP 확인)")
        self.client.get_transport().set_keepalive(5)


def run_sequence(cfg, stop, emit):
    """beam_sync_main.main() 과 같은 시퀀스. emit(kind, value) 로 GUI 에 상태를 보낸다."""
    log = bsm.log

    def check_stop():
        if stop.is_set():
            raise StopRequested()

    def wait(seconds, dut):
        end = time.monotonic() + seconds
        while True:
            check_stop()
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 0.1))
            dut.keepalive()

    # + 0.0 : -1 * 0.0 = -0.0 이 '-0' 으로 표시되는 것 방지
    steps = [(cfg["beam_sign"] * a + 0.0, a) for a in cfg["sequence"]]
    beam_angles = list(dict.fromkeys(b for b, _ in steps))
    beam_idx = {deg: i for i, deg in enumerate(beam_angles)}
    hw_angles = [bsm.HW_ANGLE_OVERRIDE.get(a, a) for a in beam_angles]
    axis = cfg["pos_axis"]

    pos = bsm.NullPositioner() if not cfg["use_pos"] else GuiPositioner(
        cfg["pos_transport"], cfg["pos_host"], cfg["pos_port"], cfg["pos_com"], cfg["pos_baud"],
        bsm.POS_EOL, on_angle=lambda v: emit("pos_angle", v))
    dut = bsm.NullDut() if not cfg["use_dut"] else GuiDutLink(
        cfg["dut_host"], cfg["dut_user"], cfg["dut_password"] or None,
        bsm.DUT_REMOTE_DIR, bsm.AGENT_WATCHDOG_S)

    os.makedirs(bsm.LOG_DIR, exist_ok=True)
    csv_path = os.path.join(bsm.LOG_DIR, f"beam_sync_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")

    dut_started = False
    dut_broken = False   # SSH 링크가 이미 죽었으면 기존 채널로 OFF 를 보내지 않고 바로 비상 차단
    pos_opened = False
    result = "완료"
    try:
        emit("status", "연결 중")

        if cfg["use_dut"]:
            cal = bsm.load_boresight_cal(bsm.NCR2_PATH, cfg["cal_sample"])
            cal_arg = ",".join(f"{cs}:{ch}:0x{cal[cs][ch]['i']:02X}:0x{cal[cs][ch]['q']:02X}"
                               for cs in sorted(cal) for ch in sorted(cal[cs]))
            log(f"[CAL] boresight calibration: {os.path.basename(bsm.NCR2_PATH)} sample #{cfg['cal_sample']}")

        # --- 포지셔너 연결 ---
        pos.open()
        pos_opened = True
        log(f"[POS] connected: {pos.query('MODEL?')}")
        pos.command(f"{axis}:SPD {cfg['pos_speed']}")
        pos.command(f"{axis}:TORQ ON")
        check_stop()

        # --- DUT 연결 / 에이전트 기동 / 전원 ON ---
        if cfg["use_dut"]:
            log(f"[DUT] connecting {cfg['dut_user']}@{cfg['dut_host']} ...")
        dut.connect()
        dut.upload()
        dut.start()
        dut_started = True
        check_stop()
        if cfg["use_dut"]:
            dut.request(f"CAL {cal_arg}")
            emit("status", "DUT 초기화 중")
            log(f"[DUT] agent ready. power on & init (bias=0x{cfg['bias']:02X}, gain=0x{cfg['gain']:02X}) ...")
        dut.request(f"INIT 0x{cfg['bias']:02X} 0x{cfg['gain']:02X} {','.join(f'{a:g}' for a in hw_angles)}",
                    timeout=120)
        log("[DUT] init done. beam table: " + ", ".join(f"#{i}={a:+g}" for i, a in enumerate(beam_angles)))
        check_stop()

        cycles = cfg["cycles"]
        log(f"시퀀스 {steps} / beam delay {cfg['beam_delay']:g}s / dwell {cfg['dwell']:g}s / "
            + (f"{cycles}회 반복" if cycles else "무한 반복 ([정지] 버튼으로 종료)"))
        emit("status", "실행 중")

        with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["cycle", "step", "beam_deg", "beam_idx", "pos_target_deg",
                             "pos_actual_deg", "t_pos_arrived", "t_beam_ack", "t_dwell_end"])
            cycle = 0
            while cycles == 0 or cycle < cycles:
                cycle += 1
                for step, (beam_deg, pos_deg) in enumerate(steps):
                    idx = beam_idx[beam_deg]

                    # 1) 포지셔너 이동 -> 도착 확인
                    emit("step", (cycle, step, f"포지셔너 {pos_deg:+g}° 이동 중"))
                    pos.move(axis, pos_deg)
                    actual = pos.wait_arrival(axis, pos_deg, bsm.POS_TOL_DEG, bsm.POS_MOVE_TIMEOUT_S,
                                              idle=lambda: (check_stop(), dut.keepalive()))
                    t_pos = datetime.now()
                    log(f"[{cycle}-{step}] positioner {axis} {pos_deg:+g} deg arrived "
                        f"(actual {actual:+.2f}), beam in {cfg['beam_delay']:g}s")

                    # 2) 도착 후 대기
                    emit("step", (cycle, step, f"빔 인가 대기 {cfg['beam_delay']:g}s"))
                    wait(cfg["beam_delay"], dut)

                    # 3) 빔 인가 -> 응답 확인
                    dut.request(f"BEAM {idx}")
                    t_beam = datetime.now()
                    emit("beam", beam_deg)
                    log(f"[{cycle}-{step}] beam #{idx} ({beam_deg:+g} deg) applied, dwell {cfg['dwell']:g}s")

                    # 4) 대기
                    emit("step", (cycle, step, f"빔 {beam_deg:+g}° 유지 {cfg['dwell']:g}s"))
                    wait(cfg["dwell"], dut)
                    t_end = datetime.now()

                    writer.writerow([cycle, step, beam_deg, idx, pos_deg, f"{actual:.2f}",
                                     t_pos.isoformat(timespec="milliseconds"),
                                     t_beam.isoformat(timespec="milliseconds"),
                                     t_end.isoformat(timespec="milliseconds")])
                    f.flush()
        log("설정된 반복 완료.")

    except StopRequested:
        result = "사용자 정지"
        log("[정지] 요청 -> 안전 종료")
    except Exception as e:
        result = "오류"
        dut_broken = isinstance(e, bsm.DutError)
        log(f"[ERROR] {type(e).__name__}: {e} -> 안전 종료")
        if not isinstance(e, (bsm.PositionerError, bsm.DutError, OSError, ValueError)):
            log(traceback.format_exc())
    finally:
        emit("status", "안전 종료 중")
        emit("step", (None, None, "종료 처리 중"))
        off_ok = False
        if dut_started and not dut_broken:
            try:
                log("[DUT] power off (약 25초) ...")
                dut.request("OFF", timeout=120)
                dut.request("QUIT")
                off_ok = True
            except Exception as e:
                log(f"[DUT][warn] 정상 종료 실패 ({e})")
        try:
            dut.close()
        except Exception:
            pass
        if dut_started and cfg["use_dut"] and not off_ok:
            emit("status", "DUT 비상 차단 중")
            try:
                bsm.dut_emergency_off(cfg["dut_host"], cfg["dut_user"], cfg["dut_password"] or None,
                                      bsm.DUT_REMOTE_DIR, link_cls=GuiDutLink)
                off_ok = True
            except Exception as e:
                log(f"[ERROR] {e}")
                emit("alert", "DUT 전원을 끄지 못했습니다.\n파이 상태를 확인하고 [DUT 전원 차단] 버튼을 "
                              "다시 누르거나 DUT 전원을 직접 차단하세요.")
        if off_ok or not dut_started:
            emit("beam", None)

        if pos_opened:
            if cfg["return_zero"] and cfg["use_pos"]:
                try:
                    pos.move(axis, 0)
                    pos.wait_arrival(axis, 0, bsm.POS_TOL_DEG, bsm.POS_MOVE_TIMEOUT_S)
                    log("[POS] 0도 복귀 완료")
                except Exception as e:
                    log(f"[POS][warn] 0도 복귀 실패: {e}")
            pos.close()

        if os.path.exists(csv_path):
            log(f"로그: {csv_path}")
        emit("finished", result)


# ==========================================================================
# GUI
# ==========================================================================
class App(tk.Tk):
    STATUS_COLORS = {
        "대기": "#555555", "연결 중": "#b8860b", "DUT 초기화 중": "#b8860b", "실행 중": "#1a7f37",
        "정지 요청됨": "#c25e00", "안전 종료 중": "#c25e00", "DUT 비상 차단 중": "#c62828",
        "DUT 전원 차단 중": "#c25e00", "완료": "#0b5cad",
        "사용자 정지": "#0b5cad", "오류": "#c62828",
    }

    def __init__(self):
        super().__init__()
        self.title("Beam Sync Controller (DUT + Positioner)")
        self.geometry("1180x760")
        self.minsize(1000, 650)

        self.events = queue.Queue()
        self.worker = None
        self.stop_event = threading.Event()
        self.closing = False
        self.t_start = None
        self.inputs = []  # (widget, 활성 상태)

        # beam_sync_main 의 log() 를 GUI 로 연결 (DutLink 내부 로그 포함)
        bsm.log = self._log_threadsafe

        self.v = {}
        settings = dict(DEFAULTS)
        settings.update(self._load_settings())
        for key, val in settings.items():
            if key not in DEFAULTS:
                continue
            self.v[key] = tk.BooleanVar(value=val) if isinstance(DEFAULTS[key], bool) else tk.StringVar(value=val)
        self.v["dut_password"] = tk.StringVar(value=bsm.DUT_PASSWORD or "")

        self._build()
        self._refresh_ports()
        self._on_transport()
        self._on_use_toggle()
        self._refresh_step_table()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(50, self._poll)

    # ---------------------------------------------------------------- layout
    def _build(self):
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Big.TLabel", font=("맑은 고딕", 16, "bold"))
        style.configure("Val.TLabel", font=("맑은 고딕", 13))
        style.configure("Start.TButton", font=("맑은 고딕", 12, "bold"), padding=8)
        style.configure("Stop.TButton", font=("맑은 고딕", 12, "bold"), padding=8)

        root = ttk.Frame(self, padding=8)
        root.pack(fill="both", expand=True)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        left = ttk.Frame(root)
        left.grid(row=0, column=0, sticky="ns", padx=(0, 8))
        right = ttk.Frame(root)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)

        # --- 시퀀스 ---
        f = ttk.LabelFrame(left, text=" 시퀀스 ", padding=6)
        f.pack(fill="x", pady=(0, 6))
        self._entry(f, 0, "포지셔너 각도 (°)", "sequence", width=28)
        self._combo(f, 1, "빔 부호 (BEAM_SIGN)", "beam_sign", ["-1", "1"])
        self._entry(f, 2, "빔 인가 지연 (s)", "beam_delay")
        self._entry(f, 3, "빔 유지 dwell (s)", "dwell")
        self._entry(f, 4, "반복 횟수 (0=무한)", "cycles")
        self.v["sequence"].trace_add("write", lambda *_: self._refresh_step_table())
        self.v["beam_sign"].trace_add("write", lambda *_: self._refresh_step_table())

        # --- DUT ---
        f = ttk.LabelFrame(left, text=" DUT (라즈베리파이) ", padding=6)
        f.pack(fill="x", pady=(0, 6))
        self._check(f, 0, "DUT 사용", "use_dut", self._on_use_toggle)
        self.dut_widgets = [
            self._entry(f, 1, "Host", "dut_host"),
            self._entry(f, 2, "User", "dut_user"),
            self._entry(f, 3, "Password", "dut_password", show="*"),
            self._entry(f, 4, "PA Bias", "bias"),
            self._entry(f, 5, "Gain", "gain"),
            self._entry(f, 6, "CAL 샘플 번호", "cal_sample"),
        ]
        ttk.Label(f, text="(비밀번호 기본값: beam_sync_main.py 의 DUT_PASSWORD)", foreground="#777").grid(
            row=7, column=0, columnspan=2, sticky="w")

        # --- 포지셔너 ---
        f = ttk.LabelFrame(left, text=" 포지셔너 TC-5594A ", padding=6)
        f.pack(fill="x", pady=(0, 6))
        self._check(f, 0, "포지셔너 사용", "use_pos", self._on_use_toggle)
        ttk.Label(f, text="연결 방식").grid(row=1, column=0, sticky="w", pady=2)
        rb = ttk.Frame(f)
        rb.grid(row=1, column=1, sticky="w")
        r1 = ttk.Radiobutton(rb, text="Serial", value="serial", variable=self.v["pos_transport"],
                             command=self._on_transport)
        r2 = ttk.Radiobutton(rb, text="TCP", value="tcp", variable=self.v["pos_transport"],
                             command=self._on_transport)
        r1.pack(side="left")
        r2.pack(side="left", padx=(8, 0))
        self.inputs += [(r1, "normal"), (r2, "normal")]

        ttk.Label(f, text="COM 포트").grid(row=2, column=0, sticky="w", pady=2)
        cf = ttk.Frame(f)
        cf.grid(row=2, column=1, sticky="w")
        self.com_combo = ttk.Combobox(cf, textvariable=self.v["pos_com"], width=10)
        self.com_combo.pack(side="left")
        self.com_btn = ttk.Button(cf, text="새로고침", width=8, command=self._refresh_ports)
        self.com_btn.pack(side="left", padx=(4, 0))
        self.inputs += [(self.com_combo, "normal"), (self.com_btn, "normal")]
        self.baud_entry = self._entry(f, 3, "Baud", "pos_baud")
        self.host_entry = self._entry(f, 4, "TCP Host", "pos_host")
        self.port_entry = self._entry(f, 5, "TCP Port", "pos_port")
        axis_combo = self._combo(f, 6, "축", "pos_axis", ["AZI", "ELV"])
        speed_combo = self._combo(f, 7, "속도 (1~10)", "pos_speed", [str(i) for i in range(1, 11)])
        rz = self._check(f, 8, "종료 시 0도 복귀", "return_zero")
        self.pos_widgets = [r1, r2, self.com_combo, self.com_btn, self.baud_entry,
                            self.host_entry, self.port_entry, axis_combo, speed_combo, rz]

        # --- 버튼 ---
        bf = ttk.Frame(left)
        bf.pack(fill="x", pady=(4, 0))
        bf.columnconfigure((0, 1), weight=1)
        self.start_btn = ttk.Button(bf, text="▶  시작", style="Start.TButton", command=self._start)
        self.start_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.stop_btn = ttk.Button(bf, text="■  정지", style="Stop.TButton", command=self._stop,
                                   state="disabled")
        self.stop_btn.grid(row=0, column=1, sticky="ew", padx=(3, 0))
        self.off_btn = ttk.Button(bf, text="⚠ DUT 전원 차단 (켜진 채 남았을 때)", command=self._dut_off)
        self.off_btn.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Button(bf, text="로그 폴더 열기", command=self._open_log_dir).grid(
            row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))

        # --- 상태 표시 ---
        sf = ttk.LabelFrame(right, text=" 상태 ", padding=8)
        sf.grid(row=0, column=0, sticky="ew")
        for c in range(4):
            sf.columnconfigure(c, weight=1)
        self.status_var = tk.StringVar(value="대기")
        self.cycle_var = tk.StringVar(value="-")
        self.pos_var = tk.StringVar(value="-")
        self.beam_var = tk.StringVar(value="OFF")
        self.phase_var = tk.StringVar(value="")
        self.elapsed_var = tk.StringVar(value="00:00:00")
        self.status_lbl = ttk.Label(sf, textvariable=self.status_var, style="Big.TLabel")
        self.status_lbl.grid(row=0, column=0, rowspan=2, sticky="w")
        for col, (title, var) in enumerate([("사이클 / 스텝", self.cycle_var),
                                             ("포지셔너 현재각", self.pos_var),
                                             ("인가 중인 빔", self.beam_var)], start=1):
            ttk.Label(sf, text=title, foreground="#777").grid(row=0, column=col, sticky="w")
            ttk.Label(sf, textvariable=var, style="Val.TLabel").grid(row=1, column=col, sticky="w")
        ttk.Label(sf, textvariable=self.phase_var, foreground="#333").grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(sf, textvariable=self.elapsed_var, foreground="#777").grid(
            row=2, column=3, sticky="w", pady=(6, 0))

        # --- 스텝 표 ---
        tf = ttk.LabelFrame(right, text=" 스텝 ", padding=6)
        tf.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        self.step_tree = ttk.Treeview(tf, columns=("step", "pos", "beam"), show="headings", height=6)
        for col, title, w in (("step", "스텝", 60), ("pos", "포지셔너 각도", 140), ("beam", "빔 틸트 각도", 140)):
            self.step_tree.heading(col, text=title)
            self.step_tree.column(col, width=w, anchor="center")
        self.step_tree.tag_configure("cur", background="#cfe8ff")
        self.step_tree.pack(fill="x")

        # --- 로그 ---
        lf = ttk.LabelFrame(right, text=" 로그 ", padding=6)
        lf.grid(row=2, column=0, sticky="nsew", pady=(6, 0))
        self.log_text = ScrolledText(lf, font=("Consolas", 9), state="disabled", wrap="word")
        self.log_text.pack(fill="both", expand=True)
        self.log_text.tag_configure("err", foreground="#c62828")
        self.log_text.tag_configure("warn", foreground="#c25e00")
        ttk.Button(lf, text="로그 지우기", command=self._clear_log).pack(anchor="e", pady=(4, 0))

    def _entry(self, parent, row, label, key, width=14, show=None):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=2, padx=(0, 6))
        e = ttk.Entry(parent, textvariable=self.v[key], width=width, show=show)
        e.grid(row=row, column=1, sticky="w", pady=2)
        self.inputs.append((e, "normal"))
        return e

    def _combo(self, parent, row, label, key, values):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=2, padx=(0, 6))
        c = ttk.Combobox(parent, textvariable=self.v[key], values=values, width=8, state="readonly")
        c.grid(row=row, column=1, sticky="w", pady=2)
        self.inputs.append((c, "readonly"))
        return c

    def _check(self, parent, row, label, key, command=None):
        c = ttk.Checkbutton(parent, text=label, variable=self.v[key], command=command)
        c.grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
        self.inputs.append((c, "normal"))
        return c

    # ---------------------------------------------------------------- helpers
    def _load_settings(self):
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_settings(self):
        data = {k: self.v[k].get() for k in DEFAULTS}
        try:
            with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def _refresh_ports(self):
        try:
            from serial.tools import list_ports
            ports = [p.device for p in list_ports.comports()]
        except Exception:
            ports = []
        self.com_combo["values"] = ports
        if ports and self.v["pos_com"].get() not in ports:
            self._log_local(f"[POS] 사용 가능한 COM 포트: {', '.join(ports)}")

    def _widget_enabled(self, w):
        """현재 설정(사용 여부, 연결 방식)에 따라 활성화돼야 하는지."""
        if w in self.dut_widgets and not self.v["use_dut"].get():
            return False
        if w in self.pos_widgets:
            if not self.v["use_pos"].get():
                return False
            serial_mode = self.v["pos_transport"].get() == "serial"
            if w in (self.com_combo, self.com_btn, self.baud_entry) and not serial_mode:
                return False
            if w in (self.host_entry, self.port_entry) and serial_mode:
                return False
        return True

    def _apply_states(self, running=False):
        for w, normal in self.inputs:
            w.configure(state="disabled" if running or not self._widget_enabled(w) else normal)

    def _on_transport(self):
        self._apply_states()

    def _on_use_toggle(self):
        self._apply_states()

    def _parse_sequence(self):
        text = self.v["sequence"].get().replace(";", ",")
        return [float(x) for x in text.replace(" ", ",").split(",") if x.strip()]

    def _refresh_step_table(self):
        if not hasattr(self, "step_tree"):
            return
        self.step_tree.delete(*self.step_tree.get_children())
        try:
            seq = self._parse_sequence()
            sign = int(self.v["beam_sign"].get())
        except ValueError:
            return
        for i, a in enumerate(seq):
            self.step_tree.insert("", "end", iid=str(i), values=(i, f"{a:+g}°", f"{sign * a + 0.0:+g}°"))

    def _highlight_step(self, step):
        for iid in self.step_tree.get_children():
            self.step_tree.item(iid, tags=())
        if step is not None and self.step_tree.exists(str(step)):
            self.step_tree.item(str(step), tags=("cur",))
            self.step_tree.see(str(step))

    def _collect_config(self):
        g = lambda k: self.v[k].get()
        cfg = {}
        try:
            cfg["sequence"] = self._parse_sequence()
            if not cfg["sequence"]:
                raise ValueError("포지셔너 각도를 하나 이상 입력하세요")
            cfg["beam_sign"] = int(g("beam_sign"))
            cfg["beam_delay"] = float(g("beam_delay"))
            cfg["dwell"] = float(g("dwell"))
            cfg["cycles"] = int(g("cycles"))
            if cfg["beam_delay"] < 0 or cfg["dwell"] < 0 or cfg["cycles"] < 0:
                raise ValueError("지연/dwell/반복 횟수는 0 이상이어야 합니다")
            cfg["use_dut"] = g("use_dut")
            cfg["dut_host"] = g("dut_host").strip()
            cfg["dut_user"] = g("dut_user").strip()
            # 입력칸이 비어 있으면 beam_sync_main.py 의 DUT_PASSWORD 사용
            cfg["dut_password"] = g("dut_password") or (bsm.DUT_PASSWORD or "")
            cfg["bias"] = int(g("bias"), 0)
            cfg["gain"] = int(g("gain"), 0)
            cfg["cal_sample"] = int(g("cal_sample"))
            cfg["use_pos"] = g("use_pos")
            cfg["pos_transport"] = g("pos_transport")
            cfg["pos_com"] = g("pos_com").strip()
            cfg["pos_baud"] = int(g("pos_baud"))
            cfg["pos_host"] = g("pos_host").strip()
            cfg["pos_port"] = int(g("pos_port"))
            cfg["pos_axis"] = g("pos_axis")
            cfg["pos_speed"] = int(g("pos_speed"))
            cfg["return_zero"] = g("return_zero")
        except ValueError as e:
            messagebox.showerror("설정 오류", f"입력값을 확인하세요.\n\n{e}")
            return None
        return cfg

    # ---------------------------------------------------------------- 로그
    def _log_threadsafe(self, msg):
        line = f"[{datetime.now().strftime('%H:%M:%S.%f')[:-3]}] {msg}"
        print(line, flush=True)
        self.events.put(("log", line))

    def _log_local(self, msg):
        self._log_threadsafe(msg)

    def _append_log(self, line):
        tag = ()
        if "[ERROR]" in line or "Traceback" in line:
            tag = ("err",)
        elif "[warn]" in line or "[정지]" in line:
            tag = ("warn",)
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n", tag)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    # ---------------------------------------------------------------- 실행 제어
    def _start(self):
        if self.worker and self.worker.is_alive():
            return
        cfg = self._collect_config()
        if cfg is None:
            return
        if not cfg["use_dut"] and not cfg["use_pos"]:
            if not messagebox.askyesno("확인", "DUT 와 포지셔너를 모두 끈 상태입니다 (모의 실행).\n계속할까요?"):
                return
        self._save_settings()
        self._refresh_step_table()
        self.stop_event.clear()
        self.t_start = time.monotonic()
        self.pos_var.set("-" if cfg["use_pos"] else "(미사용)")
        self.beam_var.set("OFF")
        self._set_status("연결 중")
        self._apply_states(running=True)
        self.start_btn.configure(state="disabled")
        self.off_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.worker = threading.Thread(target=run_sequence, args=(cfg, self.stop_event, self._emit), daemon=True)
        self.worker.start()

    def _stop(self):
        if self.worker and self.worker.is_alive() and not self.stop_event.is_set():
            self.stop_event.set()
            self._set_status("정지 요청됨")
            self._log_local("[정지] 요청됨 - 진행 중인 명령이 끝나면 안전 종료합니다 (DUT 전원 차단, 0도 복귀)")
            self.stop_btn.configure(state="disabled")

    def _dut_off(self):
        """시퀀스와 별개로 새 SSH 연결을 열어 DUT 전원만 차단한다."""
        if self.worker and self.worker.is_alive():
            return
        cfg = self._collect_config()
        if cfg is None:
            return
        if not messagebox.askyesno("DUT 전원 차단",
                                   f"{cfg['dut_user']}@{cfg['dut_host']} 에 접속해서 DUT 전원을 차단합니다.\n"
                                   "(남아 있는 에이전트를 정리하고 약 25초 걸립니다) 진행할까요?"):
            return

        def job():
            result = "완료"
            try:
                bsm.dut_emergency_off(cfg["dut_host"], cfg["dut_user"], cfg["dut_password"] or None,
                                      bsm.DUT_REMOTE_DIR, link_cls=GuiDutLink, wait_s=30)
                self._emit("beam", None)
            except Exception as e:
                result = "오류"
                bsm.log(f"[ERROR] {e}")
            self._emit("finished", result)

        self.stop_event.clear()
        self._set_status("DUT 전원 차단 중")
        self._apply_states(running=True)
        self.start_btn.configure(state="disabled")
        self.off_btn.configure(state="disabled")
        self.worker = threading.Thread(target=job, daemon=True)
        self.worker.start()

    def _emit(self, kind, value):
        self.events.put((kind, value))

    def _set_status(self, text):
        self.status_var.set(text)
        self.status_lbl.configure(foreground=self.STATUS_COLORS.get(text, "#000"))

    def _poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "log":
                    self._append_log(value)
                elif kind == "status":
                    if not (self.stop_event.is_set() and value == "실행 중"):
                        self._set_status(value)
                elif kind == "pos_angle":
                    self.pos_var.set(f"{value:+.2f}°")
                elif kind == "beam":
                    self.beam_var.set("OFF" if value is None else f"{value:+g}°")
                elif kind == "step":
                    cycle, step, phase = value
                    if cycle is not None:
                        self.cycle_var.set(f"{cycle} / {step}")
                    self.phase_var.set(phase)
                    self._highlight_step(step)
                elif kind == "alert":
                    messagebox.showerror("DUT 전원 차단 실패", value)
                elif kind == "finished":
                    self._on_finished(value)
        except queue.Empty:
            pass
        if self.t_start is not None:
            s = int(time.monotonic() - self.t_start)
            self.elapsed_var.set(f"경과 {s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}")
        self.after(50, self._poll)

    def _on_finished(self, result):
        self.t_start = None
        self._set_status(result)
        self.phase_var.set("")
        self._highlight_step(None)
        self._apply_states(running=False)
        self.start_btn.configure(state="normal")
        self.off_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        if self.closing:
            self.destroy()
        elif result == "오류":
            messagebox.showerror("오류", "실행 중 오류가 발생해 안전 종료했습니다.\n로그를 확인하세요.")

    def _open_log_dir(self):
        os.makedirs(bsm.LOG_DIR, exist_ok=True)
        os.startfile(bsm.LOG_DIR)

    def _on_close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno(
                    "종료", "실행 중입니다.\n안전 종료(DUT 전원 차단, 포지셔너 0도 복귀) 후 창을 닫을까요?"):
                return
            self.closing = True
            self._stop()
            return
        self._save_settings()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
