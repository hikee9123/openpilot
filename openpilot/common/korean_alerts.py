"""Korean alert text shared by the event producer and UI without vehicle or schema imports."""
from enum import StrEnum

# Keys match OnroadEvent.EventName in log.capnp.
REASONS = {
  "bigModelLoading": "주행 모델을 불러오는 중입니다",
  "selfdriveInitializing": "시스템 초기화 중입니다",
  "startupNoControl": "블랙박스 모드입니다",
  "invalidLkasSetting": "차로 유지 보조 설정을 확인하세요",
  "aeb": "충돌 위험으로 긴급 제동 중입니다",
  "stockAeb": "차량 긴급 제동 작동 중입니다",
  "stockLkas": "차량이 차로 이탈을 감지했습니다",
  "cameraMalfunction": "카메라 오류로 기기를 재시작하세요",
  "cameraFrameRate": "영상 처리 속도가 낮습니다. 기기를 재시작하세요",
  "locationdTemporaryError": "위치 추정에 일시적인 오류가 있습니다",
  "paramsdTemporaryError": "차량 설정값 추정 오류입니다",
  "buttonCancel": "취소 버튼이 눌렸습니다",
  "parkBrake": "주차 브레이크가 작동 중입니다",
  "pedalPressed": "페달이 눌려 있습니다",
  "steerDisengage": "운전자가 핸들을 조작 중입니다",
  "wrongCarMode": "크루즈 메인 버튼을 켜세요",
  "resumeBlocked": "SET 버튼을 누르세요",
  "carNotReady": "차량이 주행 준비 상태가 아닙니다",
  "wrongCruiseMode": "스마트 크루즈를 켜세요",
  "steerTempUnavailable": "일시적으로 조향을 사용할 수 없습니다",
  "steerTimeLimit": "차량의 조향 제한 시간에 도달했습니다",
  "outOfSpace": "저장 공간이 부족합니다",
  "belowEngageSpeed": "최소 작동 속도는 {speed}입니다",
  "sensorDataInvalid": "센서 데이터가 올바르지 않습니다",
  "tooDistracted": "전방을 주시하세요",
  "excessiveActuation": "차량 제어량이 한도를 초과했습니다",
  "overheat": "기기가 과열되었습니다",
  "wrongGear": "주행 기어가 아닙니다",
  "calibrationInvalid": "기기 장착 상태 확인 후 다시 보정하세요",
  "calibrationIncomplete": "카메라 보정 중입니다",
  "calibrationRecalibrating": "장착 위치 변경으로 다시 보정 중입니다",
  "doorOpen": "차량 문을 닫아주세요",
  "seatbeltNotLatched": "안전벨트를 착용하세요",
  "espDisabled": "차체 자세 제어 장치가 꺼져 있습니다",
  "commIssue": "프로세스 간 통신 오류입니다",
  "commIssueAvgFreq": "프로세스 간 통신 속도가 낮습니다",
  "selfdrivedLagging": "제어 지연으로 기기를 재시작하세요",
  "processNotRunning": "필수 프로세스가 중단되었습니다",
  "radarFault": "레이더 오류로 차량을 재시작하세요",
  "radarTempUnavailable": "일시적으로 레이더를 사용할 수 없습니다",
  "modeldLagging": "주행 모델 처리가 지연되고 있습니다",
  "posenetInvalid": "카메라 속도 추정 오류입니다",
  "lowMemory": "메모리 부족으로 기기를 재시작하세요",
  "accFaulted": "크루즈 오류로 차량을 재시작하세요",
  "espActive": "차체 자세 제어 장치 작동 중입니다",
  "controlsMismatch": "차량 제어 허가 상태가 일치하지 않습니다",
  "canError": "차량 CAN 신호를 확인하세요",
  "canBusMissing": "CAN 연결을 확인하세요",
  "steerUnavailable": "조향 보조 오류로 차량을 재시작하세요",
  "reverseGear": "후진 중에는 사용할 수 없습니다",
  "relayMalfunction": "차량 연결 장치의 릴레이 오류입니다",
  "speedTooHigh": "차량 속도가 너무 높습니다",
  "vehicleSensorsInvalid": "차량 센서 보정 중입니다",
}


class AlertText(StrEnum):
  TITLE = "openpilot 사용 불가"
  PARK = "P단에서는 활성화할 수 없습니다"
  NO_RESPONSE = "활성화 요청을 확인할 수 없습니다"
  WAIT = "주행 보조 준비 중입니다"
  RETRY = "MAIN을 껐다가 다시 켜세요"
  RETRY_TITLE = "활성화 재시도"
  RESTART = "주의 분산으로 재시작 전까지 사용 불가"
  LOCKOUT = "주의 분산으로 {minutes}분 후 사용 가능"
  OFFSET = "조향각 오차가 큽니다 ({value:.1f}°)"
  RATIO = "조향비가 맞지 않습니다 ({value:.1f})"
  STIFFNESS = "타이어 상태를 확인하세요 ({value:.1f})"
  SPEED_ERROR = "카메라 속도 오차 {error:.1f} m/s"
  UNKNOWN = "인게이지 조건을 확인하세요"


ALERT_CHARS = frozenset("".join(REASONS.values()) + "".join(AlertText))
