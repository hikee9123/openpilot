import subprocess
import sys
import threading
import time
from functools import partial

import raylib_nb as rl

from openpilot.common.basedir import BASEDIR
from openpilot.common.realtime import drop_realtime
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.modeld.dashboard_bundle import ALL_MODELS, DEFAULTS
from openpilot.selfdrive.modeld.lamp_models import brake_name
from openpilot.selfdrive.modeld.traffic_model import SignalCompiler, selected
from openpilot.selfdrive.controls.lib.community_scc import CurveLimit
from openpilot.selfdrive.ui.custom import RANGES, harness_connected, shutdown_step
from openpilot.selfdrive.ui.layouts.settings.custom_tabs import CustomTabs, Section
from openpilot.selfdrive.ui.layouts.settings.driving_models import DrivingModels
from openpilot.selfdrive.ui.layouts.settings.initial_cruise_speed import RepeatButton
from openpilot.selfdrive.ui.layouts.settings.operations import Operations, offroad
from openpilot.selfdrive.ui.onroad.community import last_vehicle_supported
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.widgets.label import gui_label
from openpilot.system.ui.widgets.list_view import BUTTON_HEIGHT, ItemAction, ListItem, button_item, text_item, toggle_item
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog

DETECTOR_TITLES = {"nano": "Nano", "tiny": "Tiny", "brake8": "YOLOv8n", "brake11": "YOLO11n", "turn12": "YOLOv12n"}


class ShutdownButton(RepeatButton):
  def __init__(self, text, callback, font_size):
    self._pressed_at = 0.
    super().__init__(text, lambda: callback(shutdown_step(time.monotonic() - self._pressed_at)), font_size)

  def _handle_mouse_press(self, mouse_pos):
    self._pressed_at = time.monotonic()
    super()._handle_mouse_press(mouse_pos)


class ShutdownPresets(ItemAction):
  def __init__(self):
    super().__init__(width=740)
    self.buttons = []
    for seconds in (15, 30, 60, 300):
      button = self._child(Button(tr("{} s").format(seconds), partial(ui_state.set_custom, "PowerOffSeconds", seconds),
                                  font_size=40, button_style=ButtonStyle.PILL, text_padding=0))
      button.set_touch_valid_callback(self._touch_valid)
      self.buttons.append(button)

  def _render(self, rect):
    width = rect.width / len(self.buttons)
    for i, button in enumerate(self.buttons):
      button.render(rl.Rectangle(rect.x + i * width, rect.y + (rect.height - BUTTON_HEIGHT) / 2, width - 12, BUTTON_HEIGHT))


class DisplayValue(ItemAction):
  def __init__(self, key: str):
    super().__init__(width=540)
    self.key = key
    _, low, high = RANGES[key]
    if key == "PowerOffSeconds":
      self.minus = self._child(ShutdownButton("-", lambda step: self.adjust(-step), 50))
      self.plus = self._child(ShutdownButton("+", self.adjust, 50))
    else:
      self.minus = self._child(RepeatButton("-", lambda: self.adjust(-1), 50))
      self.plus = self._child(RepeatButton("+", lambda: self.adjust(1), 50))
    self.minus.set_enabled(lambda: self.enabled and ui_state.custom[key] > low)
    self.plus.set_enabled(lambda: self.enabled and ui_state.custom[key] < high)
    for button in (self.minus, self.plus):
      button.set_touch_valid_callback(self._touch_valid)

  def adjust(self, step):
    _, low, high = RANGES[self.key]
    if self.key == "DepartureVolume":
      step *= 5
    value = min(high, max(low, ui_state.custom[self.key] + step))
    if value != ui_state.custom[self.key]:
      ui_state.set_custom(self.key, value)

  def _render(self, rect):
    y = rect.y + (rect.height - BUTTON_HEIGHT) / 2
    self.minus.render(rl.Rectangle(rect.x, y, 150, BUTTON_HEIGHT))
    self.plus.render(rl.Rectangle(rect.x + rect.width - 150, y, 150, BUTTON_HEIGHT))
    value = ui_state.custom[self.key]
    if self.key == "ParamBrightness":
      text = f"{value:+d}"
    elif self.key == "DepartureVolume":
      text = f"{value}%"
    else:
      seconds = value * 10 if self.key == "ParamAutoScreenOff" else value
      text = tr("{} s").format(seconds) if seconds else tr("Off")
    gui_label(rl.Rectangle(rect.x + 150, y, rect.width - 300, BUTTON_HEIGHT), text, 44, font_weight=FontWeight.MEDIUM,
              color=rl.WHITE, alignment=TextAlignment.CENTER)


class CustomSettingsLayout(Widget):
  def __init__(self):
    super().__init__()

    self._toggles = {}
    self._operations = Operations()
    self._models = DrivingModels(self._operations)
    self._main_steering = ui_state.params.get_bool("HyundaiMainSteering")
    self._gap_resume = self._main_steering and ui_state.params.get_bool("HyundaiGapSteeringResume")
    self._community_gap = self._read_gap()
    self._community_curve = self._read_curve()
    self._community_support = last_vehicle_supported(ui_state.CP)
    self._signals = SignalCompiler(lambda: self._models.allowed() and not self._models.compiler.busy)
    ui_state.signal_compiler = self._signals
    self._preview_worker: threading.Thread | None = None
    self._preview_failed = False

    def toggle(key, title, *description):
      dependent = key.startswith("kegman") and key not in ("kegman", "kegmanBattery")
      def enabled():
        if key == "RearBrake11":
          return not ui_state.custom["RearBrakeAI"] and self._models.editable()
        if key in ("RearBrakeAI", "RearTurnAI"):
          name = brake_name(ui_state.custom) if key == "RearBrakeAI" else "turn12"
          return self._connected_editable() and (ui_state.custom[key] or
                                                 (ui_state.custom["ShowCarTracking"] and ui_state.custom["RearLamps"] and self._signals.ready(name)))
        if key in ("VehicleMotion", "RearLamps"):
          return bool(ui_state.custom["ShowCarTracking"])
        if key == "SignalTiny":
          return not ui_state.custom["SignalDetection"] and self._models.editable()
        if key == "SignalDetection":
          return self._connected_editable() and (ui_state.custom[key] or self._signals.ready(selected(ui_state.custom)))
        return not dependent or bool(ui_state.custom["kegman"])

      item = toggle_item(lambda: tr(title), lambda: " ".join(tr(line) for line in description), bool(ui_state.custom[key]),
                         lambda value: ui_state.set_custom(key, value), enabled=enabled)
      self._toggles[key] = item.action_item
      return item

    def compile_button(names, title, description):
      def active():
        return self._signals.busy and self._signals.name is not None and self._signals.queue == names()

      def prepare():
        if active():
          self._signals.cancel.set()
        else:
          self._signals.start_batch(names())

      return button_item(lambda: tr(title), lambda: tr("Cancel") if active() else tr("COMPILE"),
                         lambda: tr(description), prepare, enabled=lambda: active() or self._models.editable())

    def installer(name, title, description, status):
      return [compile_button(lambda: (name(),), title, description),
              text_item(lambda: tr(status), lambda: self._signal_status(name()))]

    local_source = tr_noop("With ignition off, reuse verified builds or compile from bundled files. Only missing or damaged files require a download.")
    sections = {
      tr_noop("UI"): [
        Section(tr_noop("HUD metrics")),
        toggle("kegman", tr_noop("Kegman HUD"), tr_noop("If all HUD metrics are off, show CPU, GPU, GPS, steering angle and frame time.")),
        toggle("kegmanCPU", tr_noop("CPU temperature and load"),
               tr_noop("Show peak CPU temperature and the busiest core. Each value changes color independently.")),
        toggle("kegmanGPULoad", tr_noop("GPU temperature and load"),
               tr_noop("Show peak GPU temperature and GPU load. Each value changes color independently.")),
        toggle("kegmanBattery", tr_noop("Battery voltage in sidebar"),
               tr_noop("The gauge shows the input voltage independently of the HUD. The fill follows voltage.")),
        toggle("kegmanGPS", tr_noop("GPS accuracy and altitude"),
               tr_noop("Show GPS source, accuracy and altitude. QCOM may show unitless VDOP instead of horizontal accuracy.")),
        toggle("kegmanAngle", tr_noop("Steering wheel angle"),
               tr_noop("The angle turns orange beyond 30 degrees and red beyond 55 degrees in either direction.")),
        toggle("kegmanDistance", tr_noop("Lead vehicle distance"),
               tr_noop("Show lead distance next to the camera estimate. The lead distance changes color below 15 m and 5 m.")),
        toggle("kegmanSpeed", tr_noop("Lead vehicle relative speed"),
               tr_noop("A negative speed means the gap is closing.")),
        toggle("kegmanLag", tr_noop("UI frame time and car data lag"),
               tr_noop("Display frame interval and vehicle data processing lag in milliseconds.")),
        toggle("kegmanEngine", tr_noop("Engine RPM and gear"),
               tr_noop("Show measured engine speed and gear. EV appears only on identified electric vehicles.")),
        Section(tr_noop("Vehicle and camera")),
        toggle("tpms", tr_noop("Tire pressure"),
               tr_noop("Show the four tire pressures in psi next to the driver icon. Front tires are on the top row.")),
        toggle("BrakeLights", tr_noop("Brake lights"),
               tr_noop("Show red lights beside the speed unit when the vehicle reports its brake lights are on.")),
        toggle("StockSccDisplay", tr_noop("Stock SCC distance and gap"),
               tr_noop("Show the factory cruise distance and gap setting separately from model and radar estimates.")),
        toggle("ShowDebugMessage", tr_noop("Vehicle trace"),
               tr_noop("Show three lines of vehicle, signal and diagnostic data. Missing readings appear as dashes.")),
        toggle("PedalColors", tr_noop("Pedal colors on speedometer"),
               tr_noop("The speed turns red when braking and green when pressing the accelerator.")),
        toggle("DUAL_CAMERA_VIEW", tr_noop("Dual camera view"),
               tr_noop("The wide view is on the left and the road overlay on the right. If a feed stops, the remaining camera fills the screen.")),
      ],
      tr_noop("Community"): [
        Section(tr_noop("Cruise settings")),
        button_item(lambda: tr("Steering on cruise MAIN"), lambda: tr("On") if self._main_steering else tr("Off"),
                    lambda: tr("Hyundai classic CAN with stock SCC. Press MAIN to engage steering only. Applies next drive."),
                    self._choose_main_steering, enabled=self._connected_editable),
        button_item(lambda: tr("Resume steering with GAP"), lambda: tr("On") if self._gap_resume else tr("Off"),
                    lambda: tr("With MAIN on and SCC off, hold GAP for 1 to under 3 seconds and release to resume steering only."),
                    self._choose_gap_resume, enabled=lambda: self._main_steering and self._connected_editable()),
        button_item(lambda: tr("Hyundai Community SCC"), lambda: self._gap_options()[self._community_gap],
                    self._community_description, self._choose_gap, enabled=self._connected_editable),
        button_item(lambda: tr("SCC curve threshold"), lambda: f"{self._community_curve} km/h",
                    lambda: tr("Above this speed, curves can lower the SCC target. Applies next drive."),
                    self._choose_curve, enabled=lambda: self._community_gap > 0 and self._connected_editable()),
        Section(tr_noop("Screen and power")),
        ListItem(lambda: tr("Brightness offset"),
                 description=lambda: tr("Each step adjusts automatic brightness by 5% while driving and parked. The minimum scale is 20%."),
                 action_item=DisplayValue("ParamBrightness")),
        ListItem(lambda: tr("Screen fade delay"),
                 description=lambda: tr("After ignition off, the screen dims briefly before fading for one minute. Off disables automatic fading."),
                 action_item=DisplayValue("ParamAutoScreenOff")),
        toggle("ParamScreenOffAfterFade", tr_noop("Turn screen off after fading"),
               tr_noop("When disabled, the display stays dim. Touch the screen to wake it.")),
        ListItem(lambda: tr("Shutdown after driving"),
                 description=lambda: tr("After driving above 36 km/h, the timer starts at ignition off. Tap Home or open settings to cancel.") +
                                     " " + tr("Shutdown waits for updates to finish."),
                 action_item=DisplayValue("PowerOffSeconds")),
        ListItem(lambda: tr("Shutdown presets"),
                 description=lambda: tr("Hold + or - for 1, 3 or 5 seconds to adjust by 5, 10 or 60 seconds per step."),
                 action_item=ShutdownPresets()),
      ],
      tr_noop("Vehicle AI"): [
        Section(tr_noop("Tracking and motion")),
        toggle("ShowCarTracking", tr_noop("Vehicle tracking"),
               tr_noop("Yellow marks your lane, blue the left lane and green the right. Red marks close or rapidly approaching vehicles."),
               tr_noop("Fused matches take priority over camera, then radar. Ties favor the nearest vehicle. Empty lanes show None.")),
        toggle("VehicleMotion", tr_noop("Vehicle motion estimates"),
               tr_noop("With vehicle tracking on, show lead deceleration and adjacent vehicles moving toward your lane. These are estimates.")),
        toggle("RearLamps", tr_noop("Rear lamp estimates (experimental)"),
               tr_noop("Uses red brightness changes and flashing amber lights in the narrow camera. Requires vehicle tracking. May miss or misread lights.")),
        Section(tr_noop("Dashboard models")),
        compile_button(lambda: DEFAULTS, tr_noop("Compile default dashboard models"),
                       tr_noop("Prepare Nano, YOLOv8n and YOLOv12n in order. Model selection and detection settings stay unchanged.")),
        compile_button(lambda: ALL_MODELS, tr_noop("Compile all five dashboard models"), local_source),
        text_item(lambda: tr("Dashboard model preparation"), self._batch_status),
        Section(tr_noop("Brake lamps and turn signals")),
        toggle("RearBrake11", tr_noop("Use YOLO11n for brake lamps"),
               tr_noop("Off selects YOLOv8n. Disable brake lamp AI before switching models.")),
        *installer(lambda: brake_name(ui_state.custom), tr_noop("Prepare brake lamp AI"), local_source, tr_noop("Brake lamp model")),
        toggle("RearBrakeAI", tr_noop("Brake lamp AI (experimental)"),
               tr_noop("While moving, compare tracked vehicles with brake lamp detections. AI estimates can be wrong.")),
        *installer(lambda: "turn12", tr_noop("Prepare turn signal AI"), local_source, tr_noop("Turn signal model")),
        toggle("RearTurnAI", tr_noop("Turn signal AI (experimental)"),
               tr_noop("While moving, compare left and right predictions with flashing lights. Both models share a processing limit.")),
      ],
      tr_noop("Signals"): [
        Section(tr_noop("Signal recognition")),
        toggle("SignalTiny", tr_noop("Use OpenLenda Tiny"),
               tr_noop("Turn detection off to switch models. Off selects Nano. Prepare the model before enabling detection.")),
        *installer(lambda: selected(ui_state.custom), tr_noop("Prepare traffic light model"), local_source, tr_noop("Traffic light model")),
        toggle("SignalDetection", tr_noop("Traffic light detection (experimental)"),
               tr_noop("Only while stopped in Drive. The detected signal may belong to another lane. Check the intersection yourself.")),
        Section(tr_noop("Display and reminders")),
        toggle("SignalDisplay", tr_noop("Show detected signal")),
        toggle("SignalBox", tr_noop("Outline signal in narrow camera view")),
        toggle("SignalAlerts", tr_noop("Signal change reminder"),
               tr_noop("Requires departure reminders. Uses camera evidence instead of AI motion prediction. No reminder if a lead was seen.")),
        toggle("SignalChime", tr_noop("Signal change chime"),
               tr_noop("Requires signal change reminders and departure chimes.")),
        toggle("SignalLeft", tr_noop("Include left arrows with left blinker")),
        toggle("SignalDebug", tr_noop("Show signal confidence and processing time")),
        toggle("SignalLog", tr_noop("Log signal changes without images")),
      ],
      tr_noop("Departure"): [
        Section(tr_noop("Reminder triggers")),
        toggle("DepartureAlert", tr_noop("Departure reminders"),
               tr_noop("Remind me once while stopped in Drive. Always check traffic and signals before moving.")),
        toggle("DepartureLead", tr_noop("Lead vehicle departure"),
               tr_noop("Notify me when the stopped vehicle ahead starts moving away.")),
        toggle("DeparturePrediction", tr_noop("AI reminder to check the signal"),
               tr_noop("Without a lead vehicle, use a change in predicted motion. This does not detect a green light and can be wrong.")),
        toggle("DepartureMessage", tr_noop("Show departure messages")),
        toggle("DepartureSound", tr_noop("Play departure chimes")),
        Section(tr_noop("Volume and timing")),
        ListItem(lambda: tr("Departure chime volume"), action_item=DisplayValue("DepartureVolume")),
        ListItem(lambda: tr("Minimum stop time"), action_item=DisplayValue("DepartureStopSeconds")),
        ListItem(lambda: tr("Departure message duration"), action_item=DisplayValue("DepartureMessageSeconds")),
        button_item(lambda: tr("Preview departure chimes"), lambda: tr("RETRY") if self._preview_failed else tr("PLAY"),
                    lambda: tr("With ignition off, preview lead departure, AI prediction and signal change chimes in order."),
                    self._preview, enabled=self._can_preview),
      ],
      tr_noop("Model"): [
        Section(tr_noop("Model selection and compilation")),
        *self._models.items,
      ],
      tr_noop("Git"): [
        Section(tr_noop("Logging and updates")),
        *self._operations.items,
      ],
    }
    saved = ui_state.params.get("CustomParam")
    initial = saved.get("CustomTab", 0) if isinstance(saved, dict) else 0
    self._tabs = self._child(CustomTabs(sections, initial, self._tab_changed))

  def _tab_changed(self, index: int):
    ui_state.set_custom("CustomTab", index)
    if self._tabs.current == "Git":
      self._operations.check_lfs()

  def _tab_badges(self):
    badges = {}
    compiler = self._models.compiler
    if compiler.busy:
      badges["Model"] = f"{compiler.progress}%"
    elif compiler.storage_error or self._models.state.status == "failed":
      badges["Model"] = "!"

    job = self._signals
    if job.busy and job.name is not None:
      progress = f"{job.queue.index(job.name) + 1}/{len(job.queue)}"
      if len(job.queue) > 1 or job.name in ("brake8", "brake11", "turn12"):
        badges["Vehicle AI"] = progress
      if job.name in ("nano", "tiny"):
        badges["Signals"] = progress
    for name, status in job.results.copy().items():
      if status in ("failed", "storage"):
        badges["Signals" if name in ("nano", "tiny") else "Vehicle AI"] = "!"

    if self._operations.busy or self._operations.monitor.status in ("running", "requested"):
      badges["Git"] = "..."
    elif self._operations.monitor.error or self._operations.lfs_missing:
      badges["Git"] = "!"
    return badges

  @staticmethod
  def _read_gap():
    gap = ui_state.params.get("HyundaiCommunityGap")
    return gap if type(gap) is int and 1 <= gap <= 4 else 0

  def _choose_main_steering(self):
    if not self._connected_editable():
      return
    enable = not self._main_steering

    def save(answer):
      if answer == DialogResult.CONFIRM and self._connected_editable():
        if not enable:
          ui_state.params.put_bool("HyundaiGapSteeringResume", False, block=True)
          self._gap_resume = False
        ui_state.params.put_bool("HyundaiMainSteering", enable, block=True)
        self._main_steering = ui_state.params.get_bool("HyundaiMainSteering")

    if enable:
      prompt = tr("Engage steering when turning MAIN on? You control speed and braking until stock SCC is active. Brake or CANCEL to disengage.")
      gui_app.push_widget(ConfirmDialog(prompt, tr("Confirm"), callback=save))
    else:
      save(DialogResult.CONFIRM)

  def _choose_gap_resume(self):
    if not self._main_steering or not self._connected_editable():
      return
    enable = not self._gap_resume

    def save(answer):
      if answer == DialogResult.CONFIRM and self._main_steering and self._connected_editable():
        ui_state.params.put_bool("HyundaiGapSteeringResume", enable, block=True)
        self._gap_resume = ui_state.params.get_bool("HyundaiGapSteeringResume")

    if enable:
      prompt = tr("Resume steering on GAP release? You control speed and braking. GAP may also change the factory distance setting. Applies next drive.")
      gui_app.push_widget(ConfirmDialog(prompt, tr("Confirm"), callback=save))
    else:
      save(DialogResult.CONFIRM)

  @staticmethod
  def _gap_options():
    return [tr("Off")] + [tr("Gap {}").format(i) for i in range(1, 5)]

  def _community_description(self):
    support = tr("Vehicle not checked")
    if self._community_support is not None:
      support = tr("Last vehicle compatible") if self._community_support else tr("Last vehicle unavailable")
    description = tr("Experimental. Adjust active stock SCC speed at the selected gap. Classic CAN and km/h only. Applies next drive.")
    confirmation = tr("After accelerating, tap SET− within 5 seconds to confirm the suggested speed in 5 km/h steps.")
    return f"{support} · {description} {confirmation}"

  @staticmethod
  def _read_curve():
    return CurveLimit(ui_state.params.get("HyundaiCommunityCurveKph", return_default=True)).threshold

  def _connected_editable(self):
    # Standalone preparation must not unlock SCC settings or detector activation.
    return self._models.editable() and harness_connected(ui_state.sm)

  def _choose_curve(self):
    if not self._community_gap or not self._connected_editable():
      return
    speeds = range(30, 101, 5)
    options = [f"{speed} km/h" for speed in speeds]

    def select(result):
      if result == DialogResult.CONFIRM and self._community_gap and self._connected_editable():
        ui_state.params.put("HyundaiCommunityCurveKph", speeds[options.index(dialog.selection)], block=True)
        self._community_curve = self._read_curve()

    dialog = MultiOptionDialog(tr("SCC curve threshold"), options, f"{self._community_curve} km/h", callback=select)
    gui_app.push_widget(dialog)

  def _choose_gap(self):
    if not self._connected_editable():
      return
    options = self._gap_options()

    def select(result):
      if result != DialogResult.CONFIRM or not self._connected_editable():
        return
      gap = options.index(dialog.selection)

      def save(answer):
        if answer == DialogResult.CONFIRM and self._connected_editable():
          ui_state.params.put("HyundaiCommunityGap", gap, block=True)
          self._community_gap = self._read_gap()

      if gap == 0:
        save(result)
      elif gap != self._community_gap:
        prompt = tr("Enable experimental SCC button control? It can reduce and restore the set speed. Monitor speed and be ready to brake.")
        gui_app.push_widget(ConfirmDialog(prompt, tr("Confirm"), callback=save))

    dialog = MultiOptionDialog(tr("Hyundai Community SCC"), options, options[self._community_gap], callback=select)
    gui_app.push_widget(dialog)

  def _batch_status(self):
    job = self._signals
    if job.busy and job.name is not None:
      return f"{job.queue.index(job.name) + 1}/{len(job.queue)} · {self._signal_status(job.name)}"
    if not job.results:
      return tr("Checking cache") if job.busy else tr("{} of 5 usable").format(sum(job.ready(n) for n in ALL_MODELS))
    if job.status in ("cancelled", "storage"):
      return tr("Compilation cancelled") if job.status == "cancelled" else tr("Insufficient storage")
    failed = [DETECTOR_TITLES[n] for n, state in job.results.items() if state == "failed"]
    if failed:
      return tr("Failed") + " · " + ", ".join(failed)
    reused = list(job.results.values()).count("reused")
    return tr("{} ready, {} reused").format(len(job.results), reused)

  def _signal_status(self, name):
    job = self._signals
    stage = job.status if name == job.name else job.results.get(name)
    status = {"check": tr("Checking cache"), "download": tr("Preparing"), "compile": tr("Compiling model"),
              "validate": tr("Checking model"), "storage": tr("Insufficient storage"),
              "failed": tr("Preparation failed"), "cancelled": tr("Compilation cancelled")}.get(stage)
    bundled = {True: tr("Bundled"), False: tr("Bundle unavailable")}.get(job.bundled.get(name))
    if not status:
      if job.ready(name):
        status = tr("Compiled and usable")
      elif job.checked.get(name) in ("invalid", "ready"):
        status = tr("Recompile required")
      else:
        status = tr("Not prepared") if name in job.checked else tr("Checking cache")
    return " · ".join(filter(None, (DETECTOR_TITLES[name], bundled, status)))

  def _can_preview(self):
    return (offroad() and not ui_state.params.get_bool("IsDriverViewEnabled")
            and (self._preview_worker is None or not self._preview_worker.is_alive()))

  def _preview(self):
    if not self._can_preview():
      return
    volume = str(ui_state.custom["DepartureVolume"])
    self._preview_failed = False

    def play():
      try:
        drop_realtime()
        subprocess.run([sys.executable, "-m", "openpilot.selfdrive.ui.departure_sound", volume], cwd=BASEDIR,
                       check=True, timeout=6, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
      except (OSError, subprocess.SubprocessError):
        self._preview_failed = True
        cloudlog.exception("Departure chime preview failed")

    self._preview_worker = threading.Thread(target=play, daemon=True)
    self._preview_worker.start()

  def show_event(self):
    super().show_event()
    self._models.open()
    self._main_steering = ui_state.params.get_bool("HyundaiMainSteering")
    self._gap_resume = self._main_steering and ui_state.params.get_bool("HyundaiGapSteeringResume")
    self._community_gap = self._read_gap()
    self._community_curve = self._read_curve()
    self._community_support = last_vehicle_supported(ui_state.CP)
    self._signals.open()
    if self._tabs.current == "Git":
      self._operations.check_lfs()

  def _render(self, rect):
    self._operations.refresh()
    self._models.refresh()
    self._signals.refresh()
    for key, action in self._toggles.items():
      if action.get_state() != ui_state.custom[key]:
        action.set_state(bool(ui_state.custom[key]))
    self._tabs.badges = self._tab_badges()
    self._tabs.render(rect)
