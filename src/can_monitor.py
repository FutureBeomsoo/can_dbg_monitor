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

import threading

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

        # 모니터 디스플레이
        self.monitor_data = {}       # {ch: {arb_id: msg}}
        self.monitor_enabled = True  # 'm' 토글
        self.status_msgs = []        # 하단 상태 메시지 버퍼
        self.cmd_prompt = ""         # 현재 커맨드 프롬프트 표시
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

    def _display_loop(self):
        """200ms 주기로 화면 갱신"""
        while True:
            if self.monitor_enabled:
                self._refresh()
            time.sleep(0.2)

    def _refresh(self):
        """ANSI escape로 화면 클리어 후 현재 상태 출력"""
        # lock은 스냅샷 복사할 때만 잡고 즉시 해제
        with self._lock:
            snapshot = {ch: dict(ids) for ch, ids in self.monitor_data.items()}
            status_copy = list(self.status_msgs)

        # 화면 출력은 lock 밖에서 (rcv_listener 차단 안 함)
        lines = []
        lines.append("\033[2J\033[H")  # 화면 클리어 + 커서 홈
        lines.append("=== CAN Bus Monitor ===")

        lines.append("'l'=start 'p'=pause 'r'=resume 'x'=stop 'm'=monitor off  Ctrl+C=exit")

        # 채널별 사용자 로그 상태 표시
        if self.user_logger:
            state_map = {ToggleLogger.STOPPED: "STOPPED",
                         ToggleLogger.LOGGING: "LOGGING",
                         ToggleLogger.PAUSED:  "PAUSED"}
            ch_states = " | ".join(f"{ch}: {state_map[lg.state]}" for ch, lg in self.user_logger.items())
            lines.append(f" User Log: {ch_states}")
        lines.append("")

        # 채널별 CAN 메시지 (ID 기준 최신 1건)
        for ch in sorted(snapshot.keys()):
            lines.append(f"--- {ch} ({len(snapshot[ch])} IDs) ---")
            for arb_id in sorted(snapshot[ch].keys()):
                msg = snapshot[ch][arb_id]
                fd = "FD" if msg.is_fd else "  "
                lines.append(f"  {fd} 0x{arb_id:03X}  [{msg.dlc:2d}]  {msg.data.hex(' ')}")
            lines.append("")

        # 상태 메시지
        if status_copy:
            lines.append("--- Status ---")
            for s in status_copy:
                lines.append(s)
            lines.append("")

        # 커맨드 영역
        lines.append("--- Command ---")
        if self.cmd_prompt:
            lines.append(self.cmd_prompt)
        lines.append("")

        sys.stdout.write("\n".join(lines))
        sys.stdout.flush()

    def toggle_monitor(self):
        """모니터 화면 on/off 토글"""
        self.monitor_enabled = not self.monitor_enabled
        if not self.monitor_enabled:
            # 화면 정리 후 커맨드 모드 표시
            sys.stdout.write("\033[2J\033[H")
            sys.stdout.write("Monitor OFF\n")
            sys.stdout.write("'l'=start 'p'=pause 'r'=resume 'x'=stop 'm'=monitor on  Ctrl+C=exit\n\n")
            with self._lock:
                for s in self.status_msgs:
                    sys.stdout.write(s + "\n")
            sys.stdout.flush()
        self.add_status(f"[INFO] Monitor {'ON' if self.monitor_enabled else 'OFF'}")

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


def raw_input_char():
    """터미널에서 문자 1개를 즉시 읽기 (에코 없음)"""
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ch = sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return ch


def read_line(node, header="", prompt=">> "):
    """문자 단위 입력, cmd_prompt에 실시간 반영. header는 입력줄 위에 표시."""
    buf = ""
    prefix = header + "\n" + prompt if header else prompt
    node.cmd_prompt = prefix + buf
    while True:
        ch = raw_input_char()
        if ch == '\n' or ch == '\r':
            node.cmd_prompt = ""
            return buf.strip().lower()
        elif ch == '\x7f' or ch == '\x08':  # Backspace
            buf = buf[:-1]
        elif ch == '\x03':  # Ctrl+C
            raise KeyboardInterrupt
        elif ch.isprintable():
            buf += ch
        node.cmd_prompt = prefix + buf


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
                    prompt_msg = f"[USER LOG] {action_names[cmd]} Channel : 'a'=all {ch_display} 'q'=cancel"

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
