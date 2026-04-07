# import Library
import os
from pathlib import Path
import json

from functools import partial

import time
import signal

import can
import asyncio

import threading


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

        self.btn_rising_edge = {}
        self.button_pre = {}
        self.spoofing_en = False

        # 스크립트 위치 기준으로 config 경로 결정
        base_dir = os.path.dirname(os.path.abspath(__file__))
        config_path = os.path.join(base_dir, "..", "config", "can_config.json")

        with open(config_path, "r") as f:
            self.can_param = json.load(f)

        self.can_config()

    def check_sum_8xor(self, data):
        result = 0
        for i in data:
            result ^= i
        return result

    def rcv_listener(self, msg, channel):
        fd_flag = " FD" if msg.is_fd else ""
        print(f"[{channel}]{fd_flag} ID=0x{msg.arbitration_id:03X} DLC={msg.dlc} Data={msg.data.hex(' ')}")

    def can_config(self):

        # 1단계: 모든 채널의 bus를 먼저 생성 (Race Condition 방지)
        for ch in self.can_param:
            print(f"{ch} Bus Configuration")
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
            print(f"{ch} Receiver Configuration")
            param = self.can_param[ch]

            # Setting - Database ( DBC ) file Load.
            # self.load_database(ch,param)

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

    async def run_asyncio(self, ch, param):

        task1 = asyncio.create_task(self.set_asyncnotifier(ch, param))

        await task1

    def set_receiver(self, ch, param):

        # 상시 로거 (프로그램 시작 ~ 종료)
        default_log_path = self.get_path(param["default_log"])
        self.default_logger[ch] = can.Logger(default_log_path)
        print(f"[DEFAULT LOG] [{ch}] → {default_log_path}")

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

            print(f"[{ch}] run_normal_notifier")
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

        print(f"[{ch}] run_async_notifier")
        while True:
            await asyncio.sleep(1)

    def log_start(self):
        sample = next(iter(self.user_logger.values()))
        if sample.state != ToggleLogger.STOPPED:
            print("[WARN] User logging already active. Stop first ('x') before starting a new log.")
            return
        for ch in self.user_logger:
            self.user_logger[ch].start()
            print(f"[USER LOG] [{ch}] Start → {self.user_logger[ch]._log_path}")

    def log_pause(self):
        sample = next(iter(self.user_logger.values()))
        if sample.state != ToggleLogger.LOGGING:
            print("[WARN] Cannot pause. User logging is not running.")
            return
        for ch in self.user_logger:
            self.user_logger[ch].pause()
        print("[USER LOG] Paused")

    def log_resume(self):
        sample = next(iter(self.user_logger.values()))
        if sample.state != ToggleLogger.PAUSED:
            print("[WARN] Cannot resume. User logging is not paused.")
            return
        for ch in self.user_logger:
            self.user_logger[ch].resume()
        print("[USER LOG] Resumed")

    def log_stop(self):
        sample = next(iter(self.user_logger.values()))
        if sample.state == ToggleLogger.STOPPED:
            print("[WARN] User logging is already stopped.")
            return
        for ch in self.user_logger:
            self.user_logger[ch].stop()
        print("[USER LOG] Stopped (file closed)")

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


def main(args=None):

    can_bus_node = CAN_BusNode()

    print("[INFO] Commands: 'l'=start, 'p'=pause, 'r'=resume, 'x'=stop, Ctrl+C=exit")

    try:
        while True:
            cmd = input().strip().lower()
            try:
                if cmd == 'l':
                    can_bus_node.log_start()
                elif cmd == 'p':
                    can_bus_node.log_pause()
                elif cmd == 'r':
                    can_bus_node.log_resume()
                elif cmd == 'x':
                    can_bus_node.log_stop()
            except Exception as e:
                print(f"[ERROR] {e}")
    except (KeyboardInterrupt, EOFError):
        print("\n[INFO] Shutting down...")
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
