"""Six process-local trace lines shared by Hyundai code running in card.

Each printf replaces one line until cleared. An empty string hides a line,
and None restores its default. The UI receives a snapshot via carState.
"""

_lines: list[str | None] = [None] * 6


def clear() -> None:
  _lines[:] = [None] * 6


def _line(text: str | None) -> str | None:
  if text is None:
    return None
  # Keep one bounded row per slot, including when tracing multi-line messages.
  return str(text)[:256].replace("\x00", "").replace("\r", " ").replace("\n", " ")


def printf1(text: str | None) -> None:
  _lines[0] = _line(text)


def printf2(text: str | None) -> None:
  _lines[1] = _line(text)


def printf3(text: str | None) -> None:
  _lines[2] = _line(text)


def printf4(text: str | None) -> None:
  _lines[3] = _line(text)


def printf5(text: str | None) -> None:
  _lines[4] = _line(text)


def printf6(text: str | None) -> None:
  _lines[5] = _line(text)


def write_to(data, defaults: tuple[str, ...] = ()) -> None:
  for i, override in enumerate(_lines):
    default = defaults[i] if i < len(defaults) else ""
    setattr(data, f"alertTextMsg{i + 1}", default if override is None else override)
