"""Short, non-repeating departure chimes. Official alerts always take precedence."""
import numpy as np

from openpilot.selfdrive.ui.departure_alert import Departure, fresh, quiet, stopped


def make_chimes(rate: int) -> dict[Departure, np.ndarray]:
  def bell(hz):
    t = np.arange(round(rate * .28)) / rate
    envelope = np.minimum(t / .012, 1.) * np.exp(-10 * t) * np.minimum((.28 - t) / .04, 1.)
    return (.45 * envelope * np.sin(2 * np.pi * hz * t)).astype(np.float32)

  return {Departure.LEAD: np.concatenate((bell(880), bell(660))), Departure.CHECK: bell(784),
          Departure.SIGNAL: np.concatenate((bell(659), bell(784)))}


class DeparturePlayer:
  def __init__(self, rate):
    self.tones = make_chimes(rate)
    self.last_stamp = 0
    self.clip: np.ndarray | None = None

  def update(self, sm, now, blocked):
    stamp = sm.logMonoTime["uICustom"]
    event = sm.updated["uICustom"] and stamp > self.last_stamp
    if event:
      self.last_stamp = stamp
    if self.clip is None and not event:
      return
    if (blocked or not fresh(sm, "selfdriveState", now) or not quiet(sm["selfdriveState"])
        or not fresh(sm, "carState", now) or not stopped(sm["carState"])):
      self.clip = None
    elif event and fresh(sm, "uICustom", now):
      info = sm["uICustom"].userInterface
      tone = self.tones.get(info.departureChime)
      if tone is not None and 10 <= info.departureVolume <= 100:
        self.clip = tone * (info.departureVolume / 100.)
      else:
        self.clip = None

  def render(self, out):
    clip = self.clip
    if clip is not None:
      n = min(len(clip), len(out))
      out[:n] = clip[:n]
      if self.clip is clip:
        self.clip = clip[n:] if n < len(clip) else None


def preview(volume: int):
  # soundd normally stops offroad. Keep the preview's PortAudio lifetime in a separate process.
  import sounddevice as sd
  from openpilot.common.params import Params

  params = Params()

  def allowed():
    return params.get_bool("IsOffroad") and not params.get_bool("IsDriverViewEnabled") and not params.get_bool("IsEngaged")

  if not allowed() or not 10 <= volume <= 100:
    return
  rate = 48000
  tones = make_chimes(rate)
  pause = np.zeros(rate // 3, dtype=np.float32)
  samples = np.concatenate((tones[Departure.LEAD], pause, tones[Departure.CHECK], pause, tones[Departure.SIGNAL]))
  with sd.OutputStream(channels=1, samplerate=rate, dtype="float32") as stream:
    for i in range(0, len(samples), 2400):
      if not allowed():
        stream.abort()
        break
      stream.write(samples[i:i+2400] * (volume / 100.))


if __name__ == "__main__":
  import sys
  preview(int(sys.argv[1]))
