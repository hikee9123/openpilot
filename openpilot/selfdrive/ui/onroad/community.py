"""Display-only helpers for the stock SCC button controller."""


def last_vehicle_supported(cp):
  if cp is None:
    return None
  if cp.brand != "hyundai":
    return False
  from opendbc.car.hyundai.community import SafetyModel, configure_community
  if len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == SafetyModel.hyundaiCommunity:
    return True
  return configure_community(cp.as_builder(), 1)


def community_lines(status, tr):
  if not status.selectedGap:
    return ()
  labels = {
    "unsupported": tr("SCC unavailable"),
    "waiting": tr("Waiting for SCC"),
    "gap": tr("Gap mismatch"),
    "paused": tr("SCC buttons paused"),
    "stale": tr("Waiting for data"),
    "settling": tr("Checking speed"),
    "holding": tr("Holding speed"),
    "reducing": tr("SET− pending"),
    "restoring": tr("RES+ pending"),
    "timeout": tr("No SCC response"),
    "unexpected": tr("Unexpected SCC speed"),
    "imperial": tr("Requires km/h"),
    "confirming": tr("Waiting for SET response"),
  }
  state = str(status.state)
  if state not in labels:
    return ()
  title = labels[state]
  if state in ("unsupported", "imperial"):
    return (title,)
  head = f"{title}   GAP {status.actualGap or '-'}/{status.selectedGap}"
  speeds = tr("Set {}   SCC {}   Target {}").format(status.driverKph or "-", status.actualKph or "-", status.targetKph or "-")
  if state in ("timeout", "unexpected"):
    detail = tr("Paused until manual SET or RES")
  elif status.suggestedKph:
    detail = (tr("Confirming {} km/h") if state == "confirming" else tr("SET− to confirm {} km/h")).format(status.suggestedKph)
  else:
    source = tr("Curve") if status.source == "curve" else tr("Lead vehicle") if status.source == "lead" else ""
    pending = f" → {status.pendingKph}" if status.pendingKph else ""
    detail = f"{source}{pending}  km/h".strip()
  return head, speeds, detail
