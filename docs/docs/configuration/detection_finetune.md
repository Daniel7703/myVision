---
id: detection_finetune
title: Detection fine-tune loop
---

The detection fine-tune loop lets an administrator collect frames from the cameras of this myVision deployment, annotate objects, fine-tune a detection model on an immutable dataset version, and publish the exported artifact through the model manager. Every page and API route of the loop is administrator only.

The loop has four stages:

1. Build a dataset and annotate its images.
2. Freeze the dataset into an immutable version.
3. Submit a training job on that version and follow its progress.
4. Evaluate the exported artifact and publish it as a model asset.

Nothing in the loop changes a running detector. A published model becomes a candidate in the existing model management page and only runs after it is assigned to a scene and myVision restarts.

## Datasets and annotation

Datasets live in a controlled directory inside the configuration directory (`detection_datasets`, or the directory named by `DETECTION_DATASET_DIR`). Images are copied into it; the recordings and snapshots of your cameras are never modified or deleted.

### Image sources

An image can enter a dataset from three sources, and the source is recorded with the image:

| Source | What it copies |
| --- | --- |
| Paused frame | The main stream frame of a camera at a timestamp you enter |
| Event snapshot | The stored snapshot of an event |
| Upload | An image file you select |

If a source is unavailable, no empty entry and no half finished annotation is created.

### Annotation methods

The annotation page supports three ways to produce a bounding box:

- **Manual**: drag on the canvas to draw a box, then move or resize it. Boxes outside the image, boxes without area and boxes without a label are rejected with a readable error.
- **Automatic detection**: asks the on-demand detection capability for candidate boxes. Every candidate arrives unconfirmed, and it is written only after you confirm it. A candidate you adjust before confirming is recorded as corrected. When detection is unavailable, times out or fails, the page says so and you draw the box manually. "Nothing was detected" and "the request failed" are reported differently.
- **Prompt assisted segmentation**: place positive points, negative points and optionally a box prompt. The returned candidates are also unconfirmed and must be confirmed by hand. When no segmentation model is available, the page falls back to manual boxes without blocking annotation.

Each annotation stores the image size, the pixel coordinates, the label and how the box was produced.

### Labels, sequences, versions and statistics

- **Labels** belong to a dataset. Renaming a label updates every annotation that uses it. A label that is still referenced cannot be deleted unless its annotations are migrated first.
- **Sequences** group images in a stable order and record the source event and the covered time range. Deleting a sequence never deletes recordings or snapshots.
- **Versions** are immutable snapshots of the images, annotations, labels, sequence membership and creation time. Editing the dataset afterwards never changes an existing version, and a version can be reviewed as often as you like with the same result. Missing provenance is shown as unknown.
- **Statistics** report image count, annotation count, annotations per label (a label without annotations counts as zero), the box size distribution and the sequence count. The current editing state and every version can be inspected, and a train and validation split can be computed for either. The same version and the same ratio always produce the same split.

### Exports

A version can be exported as COCO, YOLO or VOC. An export contains the images, the annotations and the class definitions, and it never modifies the dataset. Archives use only relative paths inside the package and carry no credentials, tokens or host absolute paths. An export that would exceed the configured size limit is refused and leaves no partial files.

## Training

Training runs in a separate process inside a controlled directory (`detection_training`, or the directory named by `DETECTION_TRAINING_DIR`). A job keeps its own state: `queued`, `running`, `completed`, `failed` or `cancelled`. Terminal states never move backwards and record the end time and the reason.

### Submitting a job

A submission names a dataset version, a base model and the training parameters:

| Parameter | Allowed range |
| --- | --- |
| `epochs` | 1 to 1000 |
| `batch_size` | 1 to 256 |
| `input_size` | 32 to 2048, in steps of 32 |
| `learning_rate` | 0.000001 to 1.0 |
| `device` | `cpu` plus every device listed in `detection_finetune.devices` |

A value outside its range is rejected with the allowed range and the submitted value. An unusable base model or an empty dataset version is rejected and no job is created.

Base models are the imported assets of the model manager and the configured models that point at a local file. myVision+ models are not offered as a base.

### Preflight, queue and limits

Before a job starts, a preflight checks the training dependencies, the requested device and whether a running model already occupies it, the free accelerator memory, the free system memory, the workspace disk usage and the export runtime. The result is a per-item diagnosis. A job whose preflight fails stays queued and is marked blocked, it creates no files, and it does not stop later queued jobs from starting.

Jobs beyond `max_concurrent_jobs` stay queued with the reason recorded. A job that exceeds the wall clock limit, the workspace quota or the artifact quota is terminated, its intermediate files are removed and the reason is recorded in its terminal state.

Training never changes the state, the inference speed or the camera assignment of the running detection models, and it never modifies a dataset version or source media. A restart marks unfinished jobs as failed and removes their workspace residue.

### Telemetry, cancellation and artifacts

Progress and metric events carry the job identifier, a sequence number, the epoch, the loss and the metrics, and the full history of a job can be read back in the order it was produced. Administrators receive live events on the `detection_training_telemetry` WebSocket topic; the topic is not delivered to other roles.

Cancelling a queued job releases nothing and cancelling a running job stops its process and frees the device. Intermediate files are cleaned up and the cancellation is recorded. Cancelling a finished job returns a conflict.

A finished job exports an artifact and records its digest, the base model, the dataset version, the training parameters and the export time. Artifacts are written only inside the controlled directory and never overwrite a file in the model cache.

The training backend itself is provided by the deployment through `DETECTION_TRAINING_BACKEND`, which names a module that exposes `create_backend`. When no backend is available, the preflight reports it per item and no job starts.

## Acceptance and go-live

Publishing an artifact goes through the same validation and atomic publication as an uploaded model, so an incompatible output head or a class count that does not match the label map is rejected and leaves no partial files.

Before an artifact can be published, an evaluation report of that artifact must exist:

- The evaluation runs the exported model offline on the dataset version of the job and scores the predictions with the existing detection evaluation. The dataset is read only during the evaluation.
- The request must reference a report of the same job whose artifact digest matches the artifact. A missing report and a digest mismatch are both refused.
- The published asset records its origin as trained, together with the base model, the dataset version, the training job identifier, the artifact digest and the evaluation report. A field the backend cannot read is shown as unknown.

The model catalog shows the origin of every asset, and a trained asset additionally shows its base model, dataset version and training job. The license of a trained asset is the license recorded with its base model; an undeclared license is shown as undeclared.

Deletion protection applies to trained assets exactly as it does to imported ones: an asset that is referenced by a scene or a camera cannot be deleted, and deleting an asset never touches the dataset or the training job records. The artifact of a finished job can also be deleted to free space while the job record stays; a published asset keeps its own validated copy.

Assigning a trained model to a scene or to a camera uses the existing model management page. Saving the assignment reports that a restart is required, and the behavior before the restart does not change.

## Configuration

All values are optional and every one of them is also returned by the runtime configuration endpoints of the dataset and training APIs.

```yaml
detection_finetune:
  dataset_max_bytes: 21474836480
  dataset_max_file_bytes: 33554432
  export_max_bytes: 4294967296
  max_concurrent_jobs: 1
  max_wall_clock_seconds: 21600
  workspace_max_bytes: 8589934592
  artifact_max_bytes: 2147483648
  min_free_memory_bytes: 1073741824
  min_free_device_memory_bytes: 536870912
  devices: []
```

| Field | Default | Meaning |
| --- | --- | --- |
| `dataset_max_bytes` | 21474836480 | Maximum total size of the dataset storage directory |
| `dataset_max_file_bytes` | 33554432 | Maximum size of a single file in the dataset storage directory |
| `export_max_bytes` | 4294967296 | Maximum total size of one export |
| `max_concurrent_jobs` | 1 | How many training jobs may run at the same time |
| `max_wall_clock_seconds` | 21600 | Maximum runtime of a single job |
| `workspace_max_bytes` | 8589934592 | Maximum disk usage of the training workspace |
| `artifact_max_bytes` | 2147483648 | Maximum size of the artifacts of one job |
| `min_free_memory_bytes` | 1073741824 | Free system memory a job requires before it may start |
| `min_free_device_memory_bytes` | 536870912 | Free accelerator memory a job requires on the requested device |
| `devices` | `[]` | Accelerator devices a job may request; an empty list allows CPU training only |
