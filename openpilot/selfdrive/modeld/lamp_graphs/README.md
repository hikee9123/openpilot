# C3X rear lamp estimates

In Custom settings, enable **Vehicle tracking** and **Rear lamp estimates**. With ignition off, prepare the desired model and enable its AI toggle after compilation. Changing the brake model requires switching brake AI off first. Both AI toggles default to off.

The HUD adds **AI** to a lamp estimate when successive detections match one tracked vehicle and the corresponding red or flashing amber evidence. The original image estimates remain available without AI. A direction estimate does not establish that a vehicle will change lanes. Hazards are estimated from the original paired amber flashing logic. The observer only publishes display data and sends no commands.

| Selection | Pinned upstream source | Output classes in index order |
|---|---|---|
| brake8 (default) | [Sawanparuthipqr YOLOv8n](https://huggingface.co/Sawanparuthipqr/brakeLight_detection_models/blob/ea54c0d683f792684ca1ed9c9cc507fb41f5549a/Yolo/yolov8n_dir.zip) | off, on |
| brake11 | [Sawanparuthipqr YOLO11n](https://huggingface.co/Sawanparuthipqr/brakeLight_detection_models/blob/ea54c0d683f792684ca1ed9c9cc507fb41f5549a/Yolo/yolo11n_dir.zip) | off, on |
| turn12 | [Team 6 YOLOv12n](https://github.com/HsuYuHao00953141/DL2024_Team6_Turn-Signal-Detection-for-Vehicles/tree/5cc5828bc839d484a8680dd3d1285b7000c4a6ff) | right, left, off |

The checkpoints identify Ultralytics AGPL-3.0 in their metadata. Review the upstream terms before distributing models. The turn checkpoint uses the [original YOLOv12](https://github.com/sunsmarterjie/yolov12) split query/key and value layers and was trained on traffic camera images. Road camera accuracy and execution cost require validation on C3X.

## Device preparation

The [dashboard bundle](../dashboard_models/README.md) contains complete compressed ONNX files for offline preparation. The compressed JSON recipes here contain fixed ONNX protobuf segments and numbered storage references without learned tensors. If local sources are unavailable, the installer verifies the pinned download, reads only numeric ZIP members, reconstructs the graph and verifies its SHA-256 before QCOM compilation. It never deserializes the downloaded PyTorch object. Compiled artifacts in /data/traffic_models are local to the device. A warmup compares sampled output logits with the PC reference before publication. See /data/traffic_models/compile.log for the most recent compiler output.

All three models use a fixed 320 × 320 RGB input scaled to [0, 1] with bottom padding. Outputs are raw 16-bin box distributions plus class logits at strides 8, 16 and 32. The observer alternates enabled models while moving at up to five inferences per second total. It pauses for thermal or load limits, stale data and existing alerts.

## Reproducing the recipes on a development PC

The export environment used Python 3.12, torch 2.7.1, torchvision 0.22.1, ultralytics 8.3.161, ONNX 1.23.2 and ONNX Runtime 1.32.0. Run from the repository root with the original files listed above. The two brake inputs are complete ZIP files.

```sh
python -m openpilot.tools.export_lamp_graphs brake8 yolov8n_dir.zip brake8.json.gz
python -m openpilot.tools.export_lamp_graphs brake11 yolo11n_dir.zip brake11.json.gz
python -m openpilot.tools.export_lamp_graphs turn12 best.pt turn12.json.gz
```

The exporter checks the original hashes and class order, compares PyTorch and ONNX Runtime on three inputs, then checks the expected graph digest before writing the recipe. These are conversion checks. To assess accuracy, use independently labeled road footage covering day and night, signal direction, simultaneous braking, hazards, reflections and vehicle changes. Check the driving model latency, dropped frames and temperature on the target device with each model individually and with both enabled.
