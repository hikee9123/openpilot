"""Six process-local trace lines shared by Hyundai code running in card.

Each printf replaces one line until cleared. An empty string hides a line,
and None restores its default. The UI receives a snapshot via carState.
Pass default_for=carSCustom to supply a per-frame value beneath a manual override.
"""

_lines: list[str | None] = [None] * 6


def clear() -> None:
  _lines[:] = [None] * 6


def _line(text: str | None) -> str | None:
  if text is None:
    return None
  # Keep one bounded row per slot, including when tracing multi-line messages.
  return str(text)[:256].replace("\x00", "").replace("\r", " ").replace("\n", " ")


def _printf(slot: int, text: str | None, default_for) -> None:
  if default_for is None:
    _lines[slot] = _line(text)
  else:
    override = _lines[slot]
    setattr(default_for, f"alertTextMsg{slot + 1}", (_line(text) or "") if override is None else override)


def printf1(text: str | None, *, default_for=None) -> None:
  _printf(0, text, default_for)


def printf2(text: str | None, *, default_for=None) -> None:
  _printf(1, text, default_for)


def printf3(text: str | None, *, default_for=None) -> None:
  _printf(2, text, default_for)


def printf4(text: str | None, *, default_for=None) -> None:
  _printf(3, text, default_for)


def printf5(text: str | None, *, default_for=None) -> None:
  _printf(4, text, default_for)


def printf6(text: str | None, *, default_for=None) -> None:
  _printf(5, text, default_for)


def write_to(data, defaults: tuple[str, str, str] = ("", "", "")) -> None:
  first, second, third, fourth, fifth, sixth = _lines
  data.alertTextMsg1 = defaults[0] if first is None else first
  data.alertTextMsg2 = defaults[1] if second is None else second
  data.alertTextMsg3 = defaults[2] if third is None else third
  data.alertTextMsg4 = fourth or ""
  data.alertTextMsg5 = fifth or ""
  data.alertTextMsg6 = sixth or ""
