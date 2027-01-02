from openpilot.common.korean_alerts import AlertText
from openpilot.common.realtime import DT_CTRL
from openpilot.selfdrive.selfdrived.events import ET, EVENTS, EventName, Events


class MainRequest:
  """Observe Hyundai Community MAIN requests. Only the normal state machine can enable controls."""
  RESPONSE_FRAMES = round(0.5 / DT_CTRL)

  def __init__(self):
    self.started: int | None = None
    self.blocked = False
    self.changed = False
    self.hint: AlertText | None = None
    self.reasons: tuple[int, ...] = ()

  def update(self, cs, prev, events: Events, frame: int):
    self.changed = False
    rising = cs.canValid and prev.canValid and cs.cruiseState.available and not prev.cruiseState.available
    if cs.canValid and not cs.cruiseState.available:
      self.changed = self.started is not None
      self.started = None
      self.hint = None
      self.reasons = ()
    elif self.started is not None or rising:
      if rising:
        self.started = frame
        self.blocked = False
      self._check_response(cs, events, frame, rising)

    # Fault clearance or a gap in CAN data must not re-enable a rejected request.
    if self.blocked and not events.contains(ET.NO_ENTRY):
      events.add(EventName.resumeBlocked)

  def _check_response(self, cs, events: Events, frame: int, rising: bool):
    reasons = tuple(e for e in events.names if ET.NO_ENTRY in EVENTS[e])
    hint = None
    if not reasons:
      if not cs.canValid:
        return
      if cs.carSCustom.mainEngageDelay:
        hint = AlertText.WAIT
      elif self.blocked:
        hint = AlertText.NO_RESPONSE if self.hint == AlertText.NO_RESPONSE else AlertText.RETRY
      elif events.contains(ET.ENABLE):
        self.started = None
        return
      elif self.started is None or frame - self.started < self.RESPONSE_FRAMES:
        # MAIN and the normal enable event can arrive on different frames.
        return
      else:
        hint = AlertText.NO_RESPONSE

    self.changed = rising or reasons != self.reasons or hint != self.hint
    self.reasons, self.hint = reasons, hint
    self.blocked = True
