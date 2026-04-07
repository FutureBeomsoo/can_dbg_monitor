# import Library
import os
import sys
from pathlib import Path
import json
import gc

from functools import partial

import time
import signal

import can
import asyncio
import cantools

import threading
import glob as glob_mod

# 순환 GC 비활성화 — 포워딩 실시간성 확보 (참조 카운팅으로 메모리 해제)
gc.disable()


class ToggleLogger(can.Listener):
    # 상태: STOPPED(파일 없음) → LOGGING(기록 중) → PAUSED(파일 열림, 기록 정지)
    STOPPED = 0
    LOGGING = 1
    PAUSED  = 2

    def __init__(self, param, get_path_fn):
        self._param = param
        self._get_path = get_path_fn
        self._logger = None
        self._log_path = None
        self.state = self.STOPPED

    def start(self):
        if self.state != self.STOPPED:
            return False
        self._log_path = self._get_path(self._param)
        self._logger = can.Logger(self._log_path)
        self.state = self.LOGGING
        return True

    def pause(self):
        if self.state != self.LOGGING:
            return False
        self.state = self.PAUSED
        return True

    def resume(self):
        if self.state != self.PAUSED:
            return False
        self.state = self.LOGGING
        return True

    def stop(self):
        if self.state == self.STOPPED:
            return False
        if self._logger:
            self._logger.stop()
            self._logger = None
        self.state = self.STOPPED
        return True

    def on_message_received(self, msg):
        if self.state == self.LOGGING and self._logger:
            self._logger(msg)


class CAN_BusNode():
    def __init__(self):
        # Receive Message Publisher.

        self.i = 0

        # CAN Configuration.
        self.bus = {}
        self.db = {}
        self.reader = {}
        self.default_logger = {}
        self.user_logger = {}
        self.listener = {}
        self.notifiler = {}

        # DBC Decode
        self.dbc_files = []          # 검색된 DBC 파일 경로 리스트
        self.dbc = None              # 현재 로드된 cantools.Database
        self.dbc_path = None         # 현재 로드된 DBC 파일 경로
        self.decode_enabled = False  # 'd' 토글

        # 모니터 디스플레이
        self.monitor_data = {}       # {ch: {arb_id: msg}}
        self.monitor_enabled = True  # 'm' 토글
        self.status_msgs = []        # 하단 상태 메시지 버퍼
        self.cmd_prompt = ""         # 현재 커맨드 프롬프트 표시
        self.scroll_offset = 0       # 스크롤 위치
        self.filter_ids = None       # ID 필터 (None=전체, set={0x100, 0x101, ...})
        self.filter_ch = None        # 채널 필터 (None=전체, "channel0" 등)
        self._lock = threading.Lock()

        # 스크립트 위치 기준으로 config 경로 결정
        base_dir = os.path.dirname(os.path.abspath(__file__))
        config_path = os.path.join(base_dir, "..", "config", "can_config.json")

        with open(config_path, "r") as f:
            self.can_param = json.load(f)

        self.can_config()

        # 디스플레이 갱신 스레드 시작
        self._display_thread = threading.Thread(target=self._display_loop, daemon=True)
        self._display_thread.start()

    # ── 유틸리티 ──

    def check_sum_8xor(self, data):
        result = 0
        for i in data:
            result ^= i
        return result

    def add_status(self, text):
        """상태 메시지를 버퍼에 추가 (최대 10개 유지)"""
        with self._lock:
            self.status_msgs.append(text)
            if len(self.status_msgs) > 10:
                self.status_msgs.pop(0)

    # ── 모니터 디스플레이 ──

    def rcv_listener(self, msg, channel):
        """수신 메시지를 채널/ID별 dict에 저장"""
        with self._lock:
            if channel not in self.monitor_data:
                self.monitor_data[channel] = {}
            self.monitor_data[channel][msg.arbitration_id] = msg

    def _build_body(self):
        """상단 영역: 제목 + 로그 상태 + CAN 메시지 + Status"""
        with self._lock:
            snapshot = {ch: dict(ids) for ch, ids in self.monitor_data.items()}
            status_copy = list(self.status_msgs)

        lines = []
        dbc_info = ""
        if self.dbc_path:
            dbc_info = f"  |  DBC: {os.path.basename(self.dbc_path)} [{'ON' if self.decode_enabled else 'OFF'}]"
        lines.append(f"=== CAN Bus Monitor ==={dbc_info}")

        if self.user_logger:
            state_map = {ToggleLogger.STOPPED: "STOPPED",
                         ToggleLogger.LOGGING: "LOGGING",
                         ToggleLogger.PAUSED:  "PAUSED"}
            ch_states = " | ".join(f"{ch}: {state_map[self.user_logger[ch].state]}" for ch in sorted(self.user_logger.keys()))
            lines.append(f" User Log: {ch_states}")
        lines.append("")

        try:
            cols = os.get_terminal_size().columns
        except OSError:
            cols = 80

        # 필터 정보 표시
        filter_info = []
        if self.filter_ch:
            filter_info.append(f"ch={self.filter_ch}")
        if self.filter_ids:
            filter_info.append(f"id={','.join(f'0x{i:03X}' for i in sorted(self.filter_ids))}")
        if filter_info:
            lines.append(f" Filter: {' | '.join(filter_info)}")

        for ch in sorted(snapshot.keys()):
            if self.filter_ch and ch != self.filter_ch:
                continue
            visible_ids = sorted(snapshot[ch].keys())
            if self.filter_ids:
                visible_ids = [i for i in visible_ids if i in self.filter_ids]
            lines.append(f"--- {ch} ({len(visible_ids)} IDs) ---")
            for arb_id in visible_ids:
                msg = snapshot[ch][arb_id]
                fd = "FD" if msg.is_fd else "  "
                decoded = self._decode_msg(msg)
                if decoded:
                    # DBC 메시지 이름 찾기
                    try:
                        msg_name = self.dbc.get_message_by_frame_id(arb_id).name
                    except KeyError:
                        msg_name = "?"
                    lines.append(f"  {fd} 0x{arb_id:03X}  [{msg.dlc:2d}]  {msg.data.hex(' ')}")
                    lines.append(f"  {msg_name}:")
                    # 시그널을 터미널 폭에 맞게 줄바꿈
                    row = "    "
                    for k, v in decoded.items():
                        entry = f"{k}={v}"
                        if len(row) + len(entry) + 3 > cols:
                            lines.append(row)
                            row = "    "
                        if len(row) > 4:
                            row += " | "
                        row += entry
                    if len(row) > 4:
                        lines.append(row)
                else:
                    lines.append(f"  {fd} 0x{arb_id:03X}  [{msg.dlc:2d}]  {msg.data.hex(' ')}")
            lines.append("")

        if status_copy:
            lines.append("--- Status --- " + status_copy[-1])
            if len(status_copy) >= 2:
                lines.append("              " + status_copy[-2])
            lines.append("")

        return lines

    def _build_body_off(self):
        """Monitor OFF 시 상단 영역: 로그 상태 + Status"""
        with self._lock:
            status_copy = list(self.status_msgs)

        lines = []
        lines.append("Monitor OFF")

        if self.user_logger:
            state_map = {ToggleLogger.STOPPED: "STOPPED",
                         ToggleLogger.LOGGING: "LOGGING",
                         ToggleLogger.PAUSED:  "PAUSED"}
            ch_states = " | ".join(f"{ch}: {state_map[self.user_logger[ch].state]}" for ch in sorted(self.user_logger.keys()))
            lines.append(f" User Log: {ch_states}")
        lines.append("")

        if status_copy:
            lines.append("--- Status --- " + status_copy[-1])
            if len(status_copy) >= 2:
                lines.append("              " + status_copy[-2])
            lines.append("")

        return lines

    def _build_footer(self):
        """하단 영역: Command + 키 도움말 + 프롬프트"""
        monitor_key = "'m'=monitor on" if not self.monitor_enabled else "'m'=monitor off"
        lines = []
        lines.append("--- Command ---")
        lines.append(f"'l'=start 'p'=pause 'r'=resume 'x'=stop {monitor_key} 'db'=dbc 'd'=decode 'ft'=filter  Ctrl+C=exit")
        if self.cmd_prompt:
            lines.append(self.cmd_prompt)
        lines.append("")
        return lines

    def _render(self, body_lines, footer_lines):
        """body + footer를 터미널에 출력 (스크롤 오프셋 적용)"""
        try:
            cols, rows = os.get_terminal_size()
        except OSError:
            cols, rows = 80, 24

        def calc_rows(line):
            return max(1, (len(line) + cols - 1) // cols) if line else 1

        max_rows = rows - 1
        footer_total = sum(calc_rows(l) for l in footer_lines)
        body_budget = max_rows - footer_total

        # 스크롤 오프셋 범위 제한
        total_body = len(body_lines)
        max_offset = max(0, total_body - body_budget)
        self.scroll_offset = max(0, min(self.scroll_offset, max_offset))

        # 오프셋부터 body_budget만큼 표시
        visible = body_lines[self.scroll_offset:]
        body_output = []
        body_used = 0
        for line in visible:
            line_rows = calc_rows(line)
            if body_used + line_rows > body_budget:
                break
            body_output.append(line)
            body_used += line_rows

        # 스크롤 표시
        if total_body > body_budget:
            scroll_info = f" [{self.scroll_offset + 1}-{self.scroll_offset + len(body_output)}/{total_body}] ↑↓=scroll PgUp/PgDn"
        else:
            scroll_info = ""

        output = "\033[H"
        for line in body_output:
            output += line + "\033[K\n"
        for i, line in enumerate(footer_lines):
            if i == 0 and scroll_info:
                output += line + scroll_info + "\033[K\n"
            else:
                output += line + "\033[K\n"
        output += "\033[J"

        sys.stdout.write(output)
        sys.stdout.flush()

    def _display_loop(self):
        """50ms 주기로 화면 갱신"""
        while True:
            if self.monitor_enabled:
                self._render(self._build_body(), self._build_footer())
            time.sleep(0.05)

    def render_now(self):
        """즉시 화면 갱신 (Monitor ON/OFF 모두 대응)"""
        if self.monitor_enabled:
            self._render(self._build_body(), self._build_footer())
        else:
            self._render(self._build_body_off(), self._build_footer())

    def toggle_monitor(self):
        """모니터 화면 on/off 토글"""
        self.monitor_enabled = not self.monitor_enabled
        self.add_status(f"[INFO] Monitor {'ON' if self.monitor_enabled else 'OFF'}")
        self.render_now()

    # ── DBC Decode ──

    def dbc_find(self, search_path):
        """지정 경로에서 .dbc 파일 검색"""
        self.dbc_files = []
        search_dir = Path(search_path).expanduser()
        if not search_dir.exists():
            self.add_status(f"[WARN] Path not found: {search_path}")
            return
        for root, _, files in os.walk(search_dir):
            for f in files:
                if f.endswith('.dbc'):
                    self.dbc_files.append(os.path.join(root, f))
        self.dbc_files.sort()
        self.add_status(f"[DBC] Found {len(self.dbc_files)} .dbc files in {search_path}")

    def dbc_load(self, path):
        """DBC 파일 로드"""
        try:
            self.dbc = cantools.database.load_file(path)
            self.dbc_path = path
            self.add_status(f"[DBC] Loaded: {os.path.basename(path)} ({len(self.dbc.messages)} messages)")
        except Exception as e:
            self.add_status(f"[ERROR] DBC load failed: {e}")

    def dbc_unload(self):
        """DBC 파일 언로드"""
        self.dbc = None
        self.dbc_path = None
        self.decode_enabled = False
        self.add_status("[DBC] Unloaded")

    def toggle_decode(self):
        """Decode on/off 토글"""
        if not self.dbc:
            self.add_status("[WARN] No DBC loaded. Use 'db' to load first.")
            return
        self.decode_enabled = not self.decode_enabled
        self.add_status(f"[DBC] Decode {'ON' if self.decode_enabled else 'OFF'}")

    def _decode_msg(self, msg):
        """메시지를 DBC로 디코드. 실패 시 None 반환."""
        if not self.dbc or not self.decode_enabled:
            return None
        try:
            return self.dbc.decode_message(msg.arbitration_id, msg.data)
        except (KeyError, cantools.database.DecodeError):
            return None

    # ── CAN 설정 ──

    def can_config(self):

        # 1단계: 모든 채널의 bus를 먼저 생성 (Race Condition 방지)
        for ch in self.can_param:
            self.add_status(f"{ch} Bus Configuration")
            param = self.can_param[ch]
            self.bus[ch] = can.ThreadSafeBus(
                interface='socketcan',
                channel=param["can_bus"],
                bitrate=param["baudrate"],
                fd=param.get("fd", False),
                data_bitrate=param.get("data_bitrate", None),
                receive_own_messages=param["receive_own_messages"]
            )

        # 2단계: 모든 bus 생성 완료 후 receiver 스레드 시작
        rcv = {}
        for ch in self.can_param:
            self.add_status(f"{ch} Receiver Configuration")
            param = self.can_param[ch]

            # Setting - Set Receiver ( Notifier & Listener)
            rcv[ch] = threading.Thread(target=self.set_receiver, args=[ch, param])
            rcv[ch].daemon = True
            rcv[ch].start()

    # def load_database(self,ch,param):
    #
    #     # Get Database Path Parameter
    #     database_path = param["db_path"]
    #     # Get Target Database File Name Parameter
    #     target_file = param["target_db"]
    #
    #     # Find & Load Database File
    #     dbc_path = self.find_file(file_name = target_file,find_path = database_path)
    #
    #     if dbc_path:
    #         print(f"Final file location: {dbc_path}")
    #         self.db[ch] = cantools.database.load_file(dbc_path)
    #         print(self.db[ch].messages)
    #     else:
    #         print(f"'{target_file}' File not found!")

    def find_file(self, file_name, find_path=None):

        # 찾을 파일 이름
        found_path = None

        # 절대 경로가 주어진 경우 → 해당 경로에서 파일 확인
        if find_path and os.path.isabs(find_path):
            file_path = os.path.join(find_path, file_name)
            if os.path.exists(file_path):
                found_path = file_path
                print(f"File {file_name} path found.: {found_path}")

        # 특정 디렉토리에서 검색
        if not found_path and find_path:
            search_dir = Path(find_path).expanduser()
            if search_dir.exists():
                print(f"Retrieving {file_name} file from given path: {search_dir}")
                for root, _, files in os.walk(search_dir):
                    if file_name in files:
                        found_path = os.path.join(root, file_name)
                        break

        # 홈 디렉토리 및 현재 위치에서 검색
        if not found_path:
            print(f"File {file_name} not found in given path → Search Home and Current Path for {file_name} Files")
            search_dirs = [
                Path.home(),  # 사용자 홈 디렉토리 (/home/user)
                Path.cwd()  # 현재 실행 중인 디렉토리
            ]

            for directory in search_dirs:
                if directory.exists():
                    for root, _, files in os.walk(directory):
                        if file_name in files:
                            found_path = os.path.join(root, file_name)
                            break
                if found_path:
                    break

        # 시스템 전체 검색 (그 어떤 필터링도 없이 기존 방식 유지)
        if not found_path:
            print(f"{file_name} file not found even at home → Search for {file_name} files on the entire system")
            for root, _, files in os.walk("/"):
                if file_name in files:
                    found_path = os.path.join(root, file_name)
                    break

        return found_path

    # ── 수신 / 리스너 ──

    async def run_asyncio(self, ch, param):

        task1 = asyncio.create_task(self.set_asyncnotifier(ch, param))

        await task1

    def set_receiver(self, ch, param):

        # 상시 로거 (프로그램 시작 ~ 종료)
        default_log_path = self.get_path(param["default_log"])
        self.default_logger[ch] = can.Logger(default_log_path)
        self.add_status(f"[DEFAULT LOG] [{ch}] → {default_log_path}")

        # 사용자 로거 (l/p/r/x 제어)
        self.user_logger[ch] = ToggleLogger(param["user_log"], self.get_path)

        # 채널별 redirect_reader 리스트 생성
        redirect_reader = []

        if param["asyncio"]:
            asyncio.run(self.run_asyncio(ch, param))
        else:
            self.reader[ch] = can.BufferedReader()
            if param["redirect_reader"] and (param["redirect_channel"] is not None):
                for fw_ch in param["redirect_channel"]:
                    redirect_reader.append(can.RedirectReader(self.bus[fw_ch]))
            self.listener[ch] = [partial(self.rcv_listener, channel=ch), self.reader[ch], self.default_logger[ch], self.user_logger[ch]] + redirect_reader
            self.notifiler[ch] = can.Notifier(self.bus[ch], self.listener[ch])

            self.add_status(f"[{ch}] run_normal_notifier")
            while True:
                time.sleep(1)

    async def set_asyncnotifier(self, ch, param):

        # 채널별 redirect_reader 리스트 생성
        redirect_reader = []

        self.reader[ch] = can.AsyncBufferedReader()
        if param["redirect_reader"] and (param["redirect_channel"] is not None):
                for fw_ch in param["redirect_channel"]:
                    redirect_reader.append(can.RedirectReader(self.bus[fw_ch]))
        self.listener[ch] = [partial(self.rcv_listener, channel=ch), self.reader[ch], self.default_logger[ch], self.user_logger[ch]] + redirect_reader
        self.notifiler[ch] = can.Notifier(self.bus[ch], self.listener[ch], loop=asyncio.get_running_loop())

        self.add_status(f"[{ch}] run_async_notifier")
        while True:
            await asyncio.sleep(1)

    # ── 사용자 로깅 제어 ──

    def log_cmd(self, action, ch):
        """채널별 사용자 로깅 제어"""
        lg = self.user_logger[ch]
        if action == 'l':
            if lg.state != ToggleLogger.STOPPED:
                self.add_status(f"[WARN] [{ch}] Already active. Stop first ('x').")
                return
            lg.start()
            self.add_status(f"[USER LOG] [{ch}] Start → {lg._log_path}")
        elif action == 'p':
            if lg.state != ToggleLogger.LOGGING:
                self.add_status(f"[WARN] [{ch}] Not running.")
                return
            lg.pause()
            self.add_status(f"[USER LOG] [{ch}] Paused")
        elif action == 'r':
            if lg.state != ToggleLogger.PAUSED:
                self.add_status(f"[WARN] [{ch}] Not paused.")
                return
            lg.resume()
            self.add_status(f"[USER LOG] [{ch}] Resumed")
        elif action == 'x':
            if lg.state == ToggleLogger.STOPPED:
                self.add_status(f"[WARN] [{ch}] Already stopped.")
                return
            lg.stop()
            self.add_status(f"[USER LOG] [{ch}] Stopped (file closed)")

    # ── 로그 경로 ──

    def get_path(self, param):

        log_path = param["log_path"]
        log_name = param["log_file_name"]

        date_str = time.strftime('%Y%m%d', time.localtime(time.time()))
        time_str = time.strftime('%H%M%S', time.localtime(time.time()))

        # Setting - Get Logfile Save path
        log_dir = f"{log_path}/{log_name}/{date_str}"
        os.makedirs(log_dir, exist_ok=True)

        log_file_path = f"{log_dir}/{log_name}_{time_str}.log"
        if os.path.exists(log_file_path):
            i = 0
            while os.path.exists(f"{log_dir}/{log_name}_{time_str}_{i}.log"):
                i += 1
            log_file_path = f"{log_dir}/{log_name}_{time_str}_{i}.log"

        return log_file_path


KEY_UP = '\x1b[A'
KEY_DOWN = '\x1b[B'
KEY_PGUP = '\x1b[5~'
KEY_PGDN = '\x1b[6~'

def raw_input_char():
    """터미널에서 문자 1개 또는 escape sequence를 읽기 (에코 없음)"""
    import termios
    import tty
    import select
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ch = sys.stdin.read(1)
        # escape sequence 처리 (화살표, Page Up/Down)
        if ch == '\x1b':
            if select.select([fd], [], [], 0.05)[0]:
                ch += sys.stdin.read(1)
                if ch[-1] == '[':
                    if select.select([fd], [], [], 0.05)[0]:
                        ch += sys.stdin.read(1)
                        # Page Up/Down: \x1b[5~ / \x1b[6~
                        if ch[-1] in ('5', '6'):
                            if select.select([fd], [], [], 0.05)[0]:
                                ch += sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return ch


def read_line(node, header="", prompt=">> "):
    """문자 단위 입력, cmd_prompt에 실시간 반영. 화살표로 스크롤."""
    buf = ""
    prefix = header + "\n" + prompt if header else prompt
    node.cmd_prompt = prefix + buf
    if not node.monitor_enabled:
        node.render_now()
    while True:
        ch = raw_input_char()
        if ch == '\n' or ch == '\r':
            node.cmd_prompt = ""
            return buf.strip().lower()
        elif ch == '\x7f' or ch == '\x08':  # Backspace
            buf = buf[:-1]
        elif ch == '\x03':  # Ctrl+C
            raise KeyboardInterrupt
        elif ch == KEY_UP:
            node.scroll_offset = max(0, node.scroll_offset - 1)
        elif ch == KEY_DOWN:
            node.scroll_offset += 1
        elif ch == KEY_PGUP:
            node.scroll_offset = max(0, node.scroll_offset - 10)
        elif ch == KEY_PGDN:
            node.scroll_offset += 10
        elif len(ch) == 1 and ch.isprintable():
            buf += ch
        node.cmd_prompt = prefix + buf
        if not node.monitor_enabled:
            node.render_now()


def main(args=None):

    can_bus_node = CAN_BusNode()

    action_names = {'l': 'Start', 'p': 'Pause', 'r': 'Resume', 'x': 'Stop'}

    try:
        while True:
            can_bus_node.cmd_prompt = ">> "
            cmd = read_line(can_bus_node)
            try:
                if cmd in ('l', 'p', 'r', 'x'):
                    keys = sorted(can_bus_node.user_logger.keys())
                    ch_map = {str(i): ch for i, ch in enumerate(keys)}
                    ch_display = " ".join(f"'{i}'={ch}" for i, ch in enumerate(keys))
                    prompt_msg = f"Select {action_names[cmd]} Channel : 'a'=all {ch_display} 'q'=cancel"

                    while True:
                        sel = read_line(can_bus_node, header=prompt_msg)

                        if sel == 'q':
                            break
                        elif sel == 'a':
                            for ch in keys:
                                can_bus_node.log_cmd(cmd, ch)
                            break
                        elif sel in ch_map:
                            can_bus_node.log_cmd(cmd, ch_map[sel])
                            break
                        else:
                            can_bus_node.add_status(f"[WARN] Unknown selection: {sel}")

                elif cmd == 'm':
                    can_bus_node.toggle_monitor()

                elif cmd == 'd':
                    can_bus_node.toggle_decode()

                elif cmd == 'db':
                    # DBC 메뉴
                    db_menu = "'f'=find 's'=select 'u'=unload 'q'=cancel"
                    if can_bus_node.dbc_path:
                        db_menu += f"  (loaded: {os.path.basename(can_bus_node.dbc_path)})"
                    sel = read_line(can_bus_node, header=db_menu)

                    if sel == 'f':
                        # DBC 파일 검색
                        path = read_line(can_bus_node, header="Search path (e.g. /home/pbs or ~):")
                        if path:
                            can_bus_node.dbc_find(path)
                    elif sel == 's':
                        # DBC 파일 선택
                        if not can_bus_node.dbc_files:
                            can_bus_node.add_status("[WARN] No DBC files found. Use 'f' to find first.")
                        else:
                            file_list = "\n".join(f"  '{i}'={os.path.basename(f)}" for i, f in enumerate(can_bus_node.dbc_files))
                            sel2 = read_line(can_bus_node, header=f"Select DBC file: 'q'=cancel\n{file_list}")
                            if sel2 != 'q':
                                try:
                                    can_bus_node.dbc_load(can_bus_node.dbc_files[int(sel2)])
                                except (ValueError, IndexError):
                                    can_bus_node.add_status(f"[WARN] Unknown selection: {sel2}")
                    elif sel == 'u':
                        can_bus_node.dbc_unload()

                elif cmd == 'ft':
                    # 필터 메뉴
                    ft_menu = "'c'=channel 'i'=id 'r'=clear 'q'=cancel"
                    cur_filter = []
                    if can_bus_node.filter_ch:
                        cur_filter.append(f"ch={can_bus_node.filter_ch}")
                    if can_bus_node.filter_ids:
                        cur_filter.append(f"id={','.join(f'0x{i:03X}' for i in sorted(can_bus_node.filter_ids))}")
                    if cur_filter:
                        ft_menu += f"  (active: {' | '.join(cur_filter)})"
                    sel = read_line(can_bus_node, header=ft_menu)

                    if sel == 'c':
                        keys = sorted(can_bus_node.user_logger.keys())
                        ch_display = " ".join(f"'{i}'={ch}" for i, ch in enumerate(keys))
                        sel2 = read_line(can_bus_node, header=f"Select channel: 'a'=all {ch_display}")
                        if sel2 == 'a':
                            can_bus_node.filter_ch = None
                            can_bus_node.add_status("[FILTER] Channel filter cleared")
                        else:
                            try:
                                can_bus_node.filter_ch = keys[int(sel2)]
                                can_bus_node.add_status(f"[FILTER] Channel: {can_bus_node.filter_ch}")
                            except (ValueError, IndexError):
                                can_bus_node.add_status(f"[WARN] Unknown selection: {sel2}")
                    elif sel == 'i':
                        id_input = read_line(can_bus_node, header="ID filter (hex, comma-sep, e.g. 102,103,201) or 'a'=all:")
                        if id_input == 'a':
                            can_bus_node.filter_ids = None
                            can_bus_node.add_status("[FILTER] ID filter cleared")
                        else:
                            try:
                                ids = set()
                                for part in id_input.replace(' ', '').split(','):
                                    if '-' in part:
                                        start, end = part.split('-', 1)
                                        for i in range(int(start, 16), int(end, 16) + 1):
                                            ids.add(i)
                                    else:
                                        ids.add(int(part, 16))
                                can_bus_node.filter_ids = ids
                                can_bus_node.add_status(f"[FILTER] IDs: {','.join(f'0x{i:03X}' for i in sorted(ids))}")
                            except ValueError:
                                can_bus_node.add_status(f"[WARN] Invalid ID format: {id_input}")
                    elif sel == 'r':
                        can_bus_node.filter_ch = None
                        can_bus_node.filter_ids = None
                        can_bus_node.add_status("[FILTER] All filters cleared")
                    can_bus_node.scroll_offset = 0

                elif cmd:
                    can_bus_node.add_status(f"[WARN] Unknown command: '{cmd}'")
            except Exception as e:
                can_bus_node.add_status(f"[ERROR] {e}")
    except KeyboardInterrupt:
        can_bus_node.monitor_enabled = False
        sys.stdout.write("\033[2J\033[H")
        print("[INFO] Shutting down...")
        for ch in can_bus_node.notifiler:
            can_bus_node.notifiler[ch].stop()
        for ch in can_bus_node.user_logger:
            can_bus_node.user_logger[ch].stop()
        for ch in can_bus_node.default_logger:
            can_bus_node.default_logger[ch].stop()
        for ch in can_bus_node.bus:
            can_bus_node.bus[ch].shutdown()
        print("[INFO] Exit.")


if __name__ == '__main__':
    main()
