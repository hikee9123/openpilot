# C3X dashboard models

These five optional detectors supply display estimates and reminders. They are independent of the driving and driver monitoring models.

| Detector | Default batch | Additional option | Input |
| --- | --- | --- | --- |
| Traffic light | OpenLenda Nano | OpenLenda Tiny | 416 × 416 |
| Brake lamps | YOLOv8n | YOLO11n | 320 × 320 |
| Turn signals | YOLOv12n | — | 320 × 320 |

## Preparation

With ignition off, open **Settings → Custom**. Choose **Compile default dashboard models**, **Compile all five dashboard models**, or prepare one selected model. Preparation leaves all selections and detection toggles unchanged. Enable the desired detector separately after successful validation. See the [lamp setup and validation notes](../lamp_graphs/README.md).

The five gzip files are regular Git blobs totaling 41.51 MB. The installer checks the compiled artifact against the model digest, compiler identity and artifact digest. It reuses a verified build. For a rebuild it checks the local ONNX cache, then verifies and expands the bundled model. If both sources are unavailable or invalid it tries the pinned upstream download. The device needs additional space for ONNX, temporary files and compiled artifacts. The installer reserves at least 64 MiB before starting each build.

The UI checks the cache in the background. A failed build can be retried individually. Cancelling, turning on the ignition or running low on storage stops the queue. Check `/data/traffic_models/compile.log` for compiler output. Compiled artifacts stay on the device.

## Sources and changes

[manifest.json](manifest.json) records the exact upstream URLs, revisions, sizes and SHA-256 digests of the downloads, ONNX files and gzip containers. The installer uses independent pins in [dashboard_bundle.py](../dashboard_bundle.py) and [lamp_models.py](../lamp_models.py).

* [Turing Motors OpenLenda v0.1.0](https://github.com/turingmotors/openlenda/releases/tag/v0.1.0) supplies the two traffic light models. The original ONNX bytes are gzip compressed. See [Apache 2.0](LICENSES/Apache-2.0.txt).
* [Sawanparuthipqr](https://huggingface.co/Sawanparuthipqr/brakeLight_detection_models/tree/ea54c0d683f792684ca1ed9c9cc507fb41f5549a) supplies the two brake lamp checkpoints.
* [Team 6](https://github.com/HsuYuHao00953141/DL2024_Team6_Turn-Signal-Detection-for-Vehicles/tree/5cc5828bc839d484a8680dd3d1285b7000c4a6ff) supplies the turn signal checkpoint.

On 2026-12-15 the three lamp checkpoints were converted to fixed 320 × 320 ONNX graphs with raw detection heads and compressed for this bundle. See the [conversion instructions](../lamp_graphs/README.md) and [export script](../../../tools/export_lamp_graphs.py). The lamp license entries record the [Ultralytics](https://www.ultralytics.com/license) AGPL-3.0 metadata embedded in each checkpoint. See the [license text](LICENSES/AGPL-3.0.txt). Separate redistribution terms from the checkpoint authors have yet to be confirmed. Before publication, verify permission and applicable source and notice obligations for the weights and converted files.

To rebuild the bundle, verify the original download against the manifest and use `lamp_models.assemble(name, data)` for each lamp graph. Compress the verified ONNX bytes with gzip level 6, no filename and mtime zero. Update the matching pins and manifest for any model change. Run `openpilot/selfdrive/modeld/tests/test_dashboard_bundle.py` to check offline extraction and recovery.
