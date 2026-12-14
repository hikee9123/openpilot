# Experimental Hyundai Community SCC

The default is **Off**. The C3X Custom panel stores the selected following gap (1–4) in `HyundaiCommunityGap` after offroad confirmation. Zero disables it. The setting takes effect at the next vehicle initialization and persists until changed. A selected gap does not establish vehicle compatibility.

Only classic Hyundai-family CAN platforms with the standard Hyundai DBC, stock adaptive cruise and a matching safety configuration are eligible. The controller requires metric units and the selected gap. CAN FD, FCEV, passive mode, dashcam-only configurations and openpilot longitudinal control stay on their existing paths. A matching build of openpilot, opendbc and Panda firmware is required. The opendbc submodule points to the fork with the extra safety mode and CarControl fields.

## Behavior

The driver activates stock SCC. The helper issues discrete changes to its set speed while driving. Stock SCC controls the throttle and brakes. Neither pedal activation nor pedal release requests engagement or re-engagement. Factory cancel and standstill resume retain their separate control paths.

The speed forecast for a lead and the current model curvature can request reductions. Above 70 km/h the curve estimate uses a lateral acceleration budget of 1.8 m/s² with a 70 km/h floor for the curve adjustment. These are experimental tuning choices. Speed restoration requires a prior reduction and is bounded independently in the controller and Panda by the observed SCC set speed. Unexpected changes, manual input, stale data and overrides invalidate pending automatic requests. Missing feedback prevents repeated button presses. The moving adjustment range is 30–145 km/h.

A disabled helper can leave the lower set speed in effect. Monitor the instrument cluster. This feature cannot guarantee a particular speed or braking response. The driver remains responsible for braking, cancellation and speed selection.

## Validation status

Host tests cover planning, controller state, CAN packing and the Panda C safety hooks. The simulated feedback assumes a single press changes the metric setting by one km/h. Real switch acceptance, counter timing, instrument cluster behavior and vehicle dynamics remain unverified. Keep this setting off until matching firmware and vehicle-specific bench testing have established correct behavior. Verify cancellation, stale data, pedal overrides, cut-ins, curves, unexpected speed changes and loss of feedback before any controlled vehicle evaluation.
