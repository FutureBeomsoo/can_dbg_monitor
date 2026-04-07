# CAN Bus Monitor

CAN Bus 2채널 간 메시지 상호 포워딩 및 로그/모니터링 도구.

## 개요

두 개의 CAN Bus 사이에서 수신된 메시지를 상대 버스로 포워딩(Redirect)하면서, 각 버스의 메시지를 실시간 모니터링하고 로그 파일로 저장합니다.

```
 [Bus 0 노드들]                      [Bus 1 노드들]
      |                                    |
   vcan0                                vcan1
      |                                    |
      +-------- Forwarding (양방향) --------+
      |                                    |
  모니터링 + 로그                      모니터링 + 로그
  (channel0)                           (channel1)

  channel0 수신 → vcan1로 포워딩 + 로그 저장
  channel1 수신 → vcan0으로 포워딩 + 로그 저장
```

## 프로젝트 구조

```
can_monitor/
├── config/
│   └── can_config.json   # CAN 채널 설정 파일
├── src/
│   └── can_monitor.py    # 메인 모니터 프로그램
├── can_set.sh            # 실제 CAN FD 인터페이스 설정 스크립트
├── vcan_set.sh           # Virtual CAN 인터페이스 설정 스크립트 (테스트용)
├── setting.sh            # Python 환경 설정 스크립트 (venv + pip)
└── README.md
```

## 환경 설정

### 요구 사항

- Python 3.12+
- Linux (SocketCAN 지원 필요)
- `python-can` 패키지

### 설치

```bash
# 프로젝트 루트에서 실행
bash setting.sh
```

또는 수동으로:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install python-can
```

### CAN 인터페이스 설정

#### 실제 CAN FD 하드웨어 사용 시

`can_set.sh`를 실행하여 CAN FD 인터페이스를 설정합니다:

```bash
bash can_set.sh
```

설정값:

| 항목 | 값 |
|------|-----|
| Bitrate (Arbitration) | 500 Kbps |
| Sample Point | 80% |
| Data Bitrate (FD) | 2 Mbps |
| Data Sample Point | 80% |

#### Virtual CAN 인터페이스 사용 시 (테스트용)

실제 CAN 하드웨어 없이 테스트하려면 `vcan_set.sh`를 실행합니다:

```bash
sudo modprobe vcan
bash vcan_set.sh
```

## 설정 파일

`config/can_config.json`에서 각 채널을 설정합니다.

채널은 원하는 만큼 추가할 수 있으며, 각 채널의 `redirect_channel`에 포워딩 대상 채널 키 이름을 지정합니다.

```json
{
    "channel0" :
    {
        "asyncio": true,
        "can_bus": "vcan0",
        "baudrate": 500000,
        "fd": true,
        "data_bitrate": 2000000,
        "receive_own_messages": false,
        "redirect_reader": true,
        "redirect_channel": ["channel1"],
        "default_log":
        {
            "log_file_name": "rg3_ev_channel0_default",
            "log_path": "/home/pbs/Documents"
        },
        "user_log":
        {
            "log_file_name": "rg3_ev_channel0_user",
            "log_path": "/home/pbs/Documents"
        }
    }
}
```

### 설정 항목

#### 채널 설정

| 항목 | 타입 | 설명 |
|------|------|------|
| `asyncio` | bool | `true`: asyncio 기반 비동기 수신, `false`: 동기(Blocking) 수신 |
| `can_bus` | string | SocketCAN 인터페이스 이름 (예: `vcan0`, `can0`) |
| `baudrate` | int | CAN 통신 속도 (bps, 예: `500000`) |
| `fd` | bool | `true`: CAN FD 활성화, `false`: Classic CAN (기본값) |
| `data_bitrate` | int | CAN FD 데이터 페이즈 속도 (bps, 예: `2000000`). `fd: true` 시 사용 |
| `receive_own_messages` | bool | 자신이 포워딩한 메시지를 다시 수신할지 여부 |
| `redirect_reader` | bool | `true`: 수신 메시지를 `redirect_channel`로 포워딩 |
| `redirect_channel` | list | 포워딩 대상 채널 키 이름 리스트 (예: `["channel1"]`, 다중 포워딩: `["channel1", "channel2"]`) |

#### 로그 설정

각 채널에 두 종류의 로그를 독립적으로 설정합니다:

| 항목 | 설명 |
|------|------|
| `default_log` | 상시 로그 — 프로그램 시작 시 자동 생성, 종료 시 자동 저장 |
| `user_log` | 사용자 로그 — 수동 제어 (시작/일시정지/재개/정지) |

각 로그 객체의 하위 항목:

| 항목 | 타입 | 설명 |
|------|------|------|
| `log_file_name` | string | 로그 파일 이름 접두사 |
| `log_path` | string | 로그 파일 저장 디렉토리 (절대경로) |

> `receive_own_messages`는 반드시 `false`로 설정하세요. `true`로 설정 시 포워딩된 메시지가 다시 수신되어 무한 루프가 발생합니다.

## 실행

어떤 디렉토리에서든 실행 가능합니다 (설정 파일은 스크립트 위치 기준으로 자동 탐색):

```bash
source .venv/bin/activate
python src/can_monitor.py
```

## 모니터 화면

실행 시 200ms 주기로 화면이 갱신되며, CAN 메시지와 상태 정보를 실시간으로 표시합니다.

```
=== CAN Bus Monitor ===
'l'=start 'p'=pause 'r'=resume 'x'=stop 'm'=monitor off  Ctrl+C=exit
 User Log: channel0: STOPPED | channel1: STOPPED

--- channel0 (3 IDs) ---
  FD 0x0A7  [32]  89 f7 46 69 54 23 55 0d ...
  FD 0x0A8  [32]  00 f4 b5 4f c2 0b f1 5e ...
  FD 0x0A9  [32]  77 70 ef 41 17 4e a2 17 ...

--- channel1 (2 IDs) ---
  FD 0x123  [32]  ea 08 11 6d 79 71 0b 4b ...
  FD 0x322  [32]  7a 85 bd 73 70 6a 14 43 ...

--- Status ---
[DEFAULT LOG] [channel0] → .../rg3_ev_channel0_default_143022.log
[DEFAULT LOG] [channel1] → .../rg3_ev_channel1_default_143022.log
[channel0] run_async_notifier
[channel1] run_async_notifier

--- Command ---
>> _
```

### 모니터 토글 (`m`)

`m` + Enter로 모니터 화면을 on/off 전환합니다.

- **Monitor ON** (기본) — 200ms 주기로 화면 갱신, CAN ID별 최신 메시지 표시
- **Monitor OFF** — 화면 갱신 중지, 커맨드 입력이 잘 보임

모니터 상태와 관계없이 로깅/포워딩은 항상 동작합니다.

## 로깅

### 상시 로그 (default_log)

프로그램 시작 시 자동으로 로그 파일이 생성되어 모든 메시지가 기록됩니다. 프로그램 종료(`Ctrl+C`) 시 자동으로 파일이 닫히고 저장됩니다. 별도 조작이 필요 없습니다.

### 사용자 로그 (user_log)

2단계 커맨드 입력으로 **채널별** 로깅을 제어합니다.

#### 1단계: 동작 선택

| 키 | 동작 |
|----|------|
| `l` | 시작 — 새 로그 파일 생성 후 로깅 시작 (정지 상태에서만) |
| `p` | 일시정지 — 파일 유지한 채 로깅 정지 |
| `r` | 재개 — 기존 파일에 로깅 재시작 |
| `x` | 정지 — 파일 닫기 + 로깅 완전 정지 |

#### 2단계: 채널 선택

| 키 | 동작 |
|----|------|
| `a` | 전체 채널 |
| `0` | channel0 (정렬 순서 기준) |
| `1` | channel1 |
| `q` | 취소 — 1단계로 돌아감 |

잘못된 값 입력 시 경고 후 다시 채널 선택을 묻습니다.

#### 상태 전이

```
         'l'                  'p'                 'x'
STOPPED ────→ LOGGING ────→ PAUSED ────→ STOPPED
                 ↑              │
                 └──── 'r' ────┘

                 'x'
LOGGING ────────────────────────→ STOPPED
```

#### 사용 예시

```
--- Command ---
>> l                                                    ← 1단계: 시작 선택

--- Command ---
[USER LOG] Start Channel : 'a'=all '0'=channel0 '1'=channel1 'q'=cancel
>> 1                                                    ← 2단계: channel1 선택

--- Status ---
[USER LOG] [channel1] Start → .../rg3_ev_channel1_user_225402.log

--- Command ---
>> x                                                    ← 1단계: 정지 선택

--- Command ---
[USER LOG] Stop Channel : 'a'=all '0'=channel0 '1'=channel1 'q'=cancel
>> a                                                    ← 2단계: 전체 정지

--- Status ---
[USER LOG] [channel0] Already stopped.
[USER LOG] [channel1] Stopped (file closed)
```

### 종료

`Ctrl+C`로 종료합니다. 상시 로그와 사용자 로그(열려 있을 경우) 모두 자동으로 닫고 저장한 뒤 Notifier, Bus가 순서대로 정리(shutdown)됩니다.

```
^C
[INFO] Shutting down...
[INFO] Exit.
```

## 로그 파일

로그 파일은 아래 경로 구조로 생성됩니다:

```
{log_path}/{log_file_name}/{YYYYMMDD}/{log_file_name}_{HHMMSS}.log
```

- **상시 로그** — 프로그램 시작 시각 기준으로 파일 1개 생성
- **사용자 로그** — `l` 입력 시각 기준으로 매번 새 파일 생성

예시:

```
/home/pbs/Documents/
├── rg3_ev_channel0_default/                       ← 상시 로그
│   └── 20260407/
│       └── rg3_ev_channel0_default_143022.log
└── rg3_ev_channel0_user/                          ← 사용자 로그
    └── 20260407/
        ├── rg3_ev_channel0_user_143055.log        ← 첫 번째 세션
        └── rg3_ev_channel0_user_225402.log        ← 두 번째 세션
```

## 동작 방식

### 메시지 처리 흐름

```
커널 RX 버퍼 → Notifier → rcv_listener     (모니터 화면용 dict 저장)
                        → default_logger   (상시 로그 파일 기록)
                        → user_logger      (사용자 로그, 상태에 따라 기록)
                        → RedirectReader   (상대 채널 Bus 커널 TX 큐로 포워딩)
```

### 스레드 구조

```
[메인 스레드]             [수신 스레드 ch0/ch1]    [디스플레이 스레드]
 커맨드 입력 처리          Notifier 루프            200ms 주기 화면 갱신
 read_line()              rcv_listener             _refresh()
 log_cmd()                logger → RedirectReader
```

- 메인 스레드의 입력/로깅 제어는 CAN 수신/포워딩에 영향 없음 (별도 스레드)
- `_lock`은 `monitor_data` dict의 동시 접근 보호용 (스냅샷 복사 시에만 잠금)
- `gc.disable()`로 Python GC 일시정지 방지 — 포워딩 실시간성 확보

### 초기화 순서

1. `can_config.json`을 읽어 채널 설정을 로드
2. 모든 채널의 `ThreadSafeBus`를 먼저 생성 (채널 간 참조 시 Race Condition 방지)
3. 채널별로 수신 스레드를 생성하여 Notifier 시작
4. 디스플레이 갱신 스레드 시작

## 테스트

vcan 인터페이스 설정 후 `cansend` / `candump`로 동작을 확인합니다.

```bash
# 터미널 1: 모니터 실행
source .venv/bin/activate
python src/can_monitor.py

# 터미널 2: vcan0에 메시지 전송 → channel0 수신 → vcan1로 포워딩
cansend vcan0 123#0102030405060708

# 터미널 3: vcan1에서 포워딩된 메시지 확인
candump vcan1

# CAN FD 프레임 전송 테스트 (64byte)
cansend vcan0 123##1.00112233445566778899AABBCCDDEEFF00112233445566778899AABBCCDDEEFF00112233445566778899AABBCCDDEEFF00112233445566778899AABBCCDDEEFF
```

`can-utils` 패키지가 필요합니다:

```bash
sudo apt install can-utils
```
