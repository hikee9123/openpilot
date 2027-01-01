import json

from openpilot.common.params import Params


def read_json_file(file_path: str):
  value = Params().get(file_path)
  if not value:
    return {}
  try:
    result = json.loads(value)
  except (json.JSONDecodeError, UnicodeDecodeError):
    return {}
  return result if isinstance(result, dict) else {}
