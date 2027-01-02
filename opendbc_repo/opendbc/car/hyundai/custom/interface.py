from opendbc.car import get_safety_config, structs


def get_params(ret, candidate):
  from openpilot.common.params import Params

  params = Params()
  disengage_on_accelerator = params.get_bool("DisengageOnAccelerator")

  if not disengage_on_accelerator:
    ret.safetyConfigs = [get_safety_config(structs.CarParams.SafetyModel.hyundaiCommunity)]
    return True

  return False
