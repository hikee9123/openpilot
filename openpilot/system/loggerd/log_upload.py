from collections.abc import Callable
from contextlib import contextmanager

from openpilot.common.params import Params
from openpilot.common.utils import CallbackReader, get_upload_stream


class UploadDisabled(Exception):
  pass


def require_uploads(params: Params) -> None:
  if not params.get_bool("UploadLogs"):
    raise UploadDisabled("Log uploads are disabled")


@contextmanager
def log_upload_stream(path: str, compress: bool, params: Params, callback: Callable | None = None):
  require_uploads(params)
  stream, size = get_upload_stream(path, compress)

  def on_read(sent: int) -> None:
    # Stop before handing the next chunk to HTTP, even if the upload started while enabled.
    require_uploads(params)
    if callback is not None:
      callback(size, sent)

  with stream:
    require_uploads(params)  # compression can take time
    yield CallbackReader(stream, on_read), size
