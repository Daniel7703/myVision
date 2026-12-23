"""Request bodies for the detection model manager API."""

from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from myVision.detectors.detector_config import (
    InputDTypeEnum,
    InputTensorEnum,
    ModelTypeEnum,
    PixelFormatEnum,
)


class DetectionModelMetadata(BaseModel):
    """Optional metadata supplied while importing a detection model.

    Anything the caller leaves out is inferred from the model file itself.
    """

    model_type: ModelTypeEnum | None = Field(
        default=None,
        description="Post-processing family, such as 'yolo-generic'.",
    )
    preset: Literal["yolo26n"] | None = Field(
        default=None,
        description="'yolo26n' applies 640x640 NCHW RGB float and yolo-generic.",
    )
    license: str | None = Field(
        default=None,
        max_length=64,
        description="License identifier recorded with the imported asset, such as 'AGPL-3.0'.",
    )
    input_layout: InputTensorEnum | None = Field(
        default=None,
        description="Input layout. Inferred from the model shape if omitted.",
    )
    input_pixel_format: PixelFormatEnum | None = Field(
        default=None,
        description="Input color format. Defaults to 'rgb'.",
    )
    input_dtype: InputDTypeEnum | None = Field(
        default=None,
        description="Input data type. Inferred from the model if omitted.",
    )
    expected_classes: int | None = Field(
        default=None,
        ge=1,
        le=10000,
        description="Class count used when the output does not reveal it.",
    )

    model_config = ConfigDict(extra="forbid")


class DetectionModelUrlImportBody(BaseModel):
    """Import a detection model from an HTTPS URL."""

    url: str = Field(description="HTTPS URL of the model file.")
    model_bin_url: str | None = Field(
        default=None,
        description="OpenVINO .bin URL when the model is an IR .xml.",
    )
    labelmap_url: str | None = Field(
        default=None,
        description="Optional .txt labelmap URL.",
    )
    model_filename: str | None = Field(
        default=None,
        description="Original model filename. Derived from the URL if omitted.",
    )
    labelmap_filename: str | None = Field(
        default=None,
        description="Optional original labelmap filename.",
    )
    metadata: DetectionModelMetadata | None = Field(
        default=None,
        description="Optional metadata overrides for the imported model.",
    )


class DetectionModelArtifactBody(BaseModel):
    """Register an optimized artifact for a configured detection model."""

    backend: str = Field(
        max_length=64,
        description="Backend the artifact targets, such as 'openvino:GPU' or 'rknn'.",
    )
    path: str | None = Field(
        default=None,
        description="Absolute path of an artifact file inside the model cache directory.",
    )
    url: str | None = Field(
        default=None,
        description="HTTPS URL to download the artifact from.",
    )
    filename: str | None = Field(
        default=None,
        description="Artifact filename. Derived from the URL if omitted.",
    )
    companion_path: str | None = Field(
        default=None,
        description="Path of the .bin companion of an OpenVINO IR artifact.",
    )
    companion_url: str | None = Field(
        default=None,
        description="HTTPS URL of the .bin companion of an OpenVINO IR artifact.",
    )

    model_config = ConfigDict(extra="forbid")


class ValidateDetectionModelBody(BaseModel):
    """Validate an imported model or a pending labelmap against it."""

    model_id: str = Field(description="Identifier of an imported model asset.")
    model_type: ModelTypeEnum | None = Field(
        default=None,
        description="Override the recorded model type for this validation.",
    )
    preset: Literal["yolo26n"] | None = Field(
        default=None,
        description="Validate against a named import preset.",
    )
    expected_classes: int | None = Field(
        default=None,
        ge=1,
        le=10000,
        description="Class count used when the output does not reveal it.",
    )
    labelmap_class_count: int | None = Field(
        default=None,
        ge=1,
        le=10000,
        validation_alias=AliasChoices(
            "labelmap_class_count", "labelmap_classes", "classes"
        ),
        description="Labelmap class count to validate.",
    )
    labelmap_text: str | None = Field(
        default=None,
        description="Labelmap content to validate instead of the stored one.",
    )

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class DetectionModelPublishBody(BaseModel):
    """Publish the exported artifact of a training job as a model asset."""

    report_id: str | None = Field(
        default=None,
        description=(
            "Identifier of the evaluation report that accepts the artifact. An "
            "evaluation of this artifact is required before it can be published."
        ),
    )

    model_config = ConfigDict(extra="forbid")
