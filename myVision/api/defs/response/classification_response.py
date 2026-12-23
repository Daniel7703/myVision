from pydantic import BaseModel, Field, RootModel


class FacesResponse(RootModel[dict[str, list[str]]]):
    """Response model for the get_faces endpoint.

    Returns a mapping of face names to lists of image filenames.
    Each face name corresponds to a directory in the faces folder,
    and the list contains the names of image files for that face.

    Example:
        {
            "john_doe": ["face1.webp", "face2.jpg"],
            "jane_smith": ["face3.png"]
        }
    """

    root: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Dictionary mapping face names to lists of image filenames",
    )


class FaceRecognitionResponse(BaseModel):
    """Response model for face recognition endpoint.

    Returns the result of attempting to recognize a face from an uploaded image.
    """

    success: bool = Field(description="Whether the face recognition was successful")
    score: float | None = Field(
        default=None, description="Confidence score of the recognition (0-1)"
    )
    face_name: str | None = Field(
        default=None, description="The recognized face name if successful"
    )
    is_unknown: bool = Field(
        default=False,
        description="Whether the confidence was too low to trust the recognized name",
    )


class FaceBatchRegistrationResponse(BaseModel):
    """Response model for batch face registration.

    Reports whether every sample was registered and identifies the first
    failing sample when validation or writing fails.
    """

    success: bool = Field(
        description="Whether every face sample was registered successfully"
    )
    message: str = Field(description="Human readable result message")
    registered: int | None = Field(
        default=None, description="Number of samples written to the face library"
    )
    failed_index: int | None = Field(
        default=None, description="Zero based index of the first failing sample"
    )
    error: str | None = Field(
        default=None, description="Machine readable error code when registration fails"
    )


class LicensePlateRecognitionResponse(BaseModel):
    """Response model for license plate recognition endpoint.

    Returns the result of attempting to read a license plate from an uploaded
    crop of a camera frame.
    """

    success: bool = Field(
        description="Whether the license plate recognition was successful"
    )
    plate: str | None = Field(
        default=None, description="The recognized license plate text"
    )
    confidence: float | None = Field(
        default=None, description="Confidence score of the recognition (0-1)"
    )
    message: str | None = Field(
        default=None, description="Error message when recognition fails"
    )
    reason: str | None = Field(
        default=None,
        description="Machine readable rejection reason when recognition fails",
    )
    verification: str | None = Field(
        default=None,
        description="Verification status of the accepted manual plate",
    )
    area: int | None = Field(
        default=None,
        description="Plate area in detect pixels when source size is known",
    )
    min_area: int | None = Field(
        default=None, description="Configured minimum plate area for the camera"
    )
    area_approximate: bool = Field(
        default=False,
        description="Whether the area is approximate because source dimensions were not provided",
    )
