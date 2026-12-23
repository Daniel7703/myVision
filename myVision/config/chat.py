"""Chat configuration, including the optional agent harness."""

from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from myVision.util.env import EnvString

from .base import FrigateBaseModel

__all__ = [
    "ChatAttachmentsConfig",
    "ChatCameraTuningConfig",
    "ChatConfig",
    "ChatHarnessConfig",
    "ChatModelConfig",
    "ChatRuntimeConfig",
    "ChatSkillDeploymentConfig",
    "ChatSkillRuntimeConfig",
    "ChatSkillsConfig",
]


class ChatModelConfig(FrigateBaseModel):
    """Deprecated OpenAI compatible harness model.

    Kept so existing configurations still load. Chat now uses the model of the
    Generative AI provider that serves the chat role, so this block is ignored.
    """

    base_url: str = Field(
        default="",
        title="Model base URL",
        description="OpenAI compatible API base URL, for example https://api.openai.com/v1.",
    )
    model: str = Field(
        default="",
        title="Model name",
        description="Model name the harness sends to the API.",
    )
    api_key: EnvString | None = Field(
        default=None,
        title="API key",
        description="Credential for the model API. It is stored masked in the myVision configuration.",
    )

    @model_validator(mode="after")
    def validate_model(self) -> Self:
        """Reject a model override that cannot be used."""
        base_url = self.base_url.strip()

        if not base_url:
            raise ValueError("chat.harness.model.base_url is required")

        if not base_url.startswith(("http://", "https://")):
            raise ValueError(
                "chat.harness.model.base_url must start with http:// or https://"
            )

        if not self.model.strip():
            raise ValueError("chat.harness.model.model is required")

        if not self.api_key:
            raise ValueError("chat.harness.model.api_key is required")

        return self


class ChatRuntimeConfig(FrigateBaseModel):
    """Deprecated generation parameters for harness runs.

    Kept for compatibility. Harness runs now use the provider and sidecar
    defaults, so this block is ignored.
    """

    temperature: float = Field(
        default=0.0,
        ge=0.0,
        le=2.0,
        title="Temperature",
        description="Sampling temperature. Lower values make answers more deterministic.",
    )
    max_tokens: int = Field(
        default=2048,
        ge=1,
        le=131072,
        title="Max output tokens",
        description="Upper bound on tokens the model may answer with in one run.",
    )
    timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        le=600,
        title="Model timeout",
        description="Seconds a single model request may take before it fails.",
    )
    max_retries: int = Field(
        default=2,
        ge=0,
        le=10,
        title="Model retries",
        description="How often a failed model request is retried.",
    )


class ChatHarnessConfig(FrigateBaseModel):
    """Where the chat agent harness is and how runs are created on it."""

    enabled: bool = Field(
        default=False,
        title="Enable agent harness",
        description="Answer chat with the agent harness instead of the built-in tool loop. When the harness cannot serve a request, chat falls back to the built-in loop and says so.",
    )
    url: str = Field(
        default="",
        title="Harness URL",
        description="Base URL of the harness, for example http://chat-agent:8000.",
    )
    agent: Literal["react", "deep"] = Field(
        default="react",
        title="Agent",
        description="Which prebuilt agent answers chat requests. 'react' is the general purpose agent, 'deep' also plans its work in steps.",
    )
    mode: Literal["readonly", "full"] = Field(
        default="readonly",
        title="Permission mode",
        description="What a run may do. 'readonly' only offers read tools, 'full' also offers write tools, which still pause for approval.",
    )
    mcp_host: str = Field(
        default="0.0.0.0",
        title="MCP host",
        description="Address the MCP tool endpoint binds to. It must never be myVision's internal port.",
    )
    mcp_port: int = Field(
        default=5002,
        ge=1,
        le=65535,
        title="MCP port",
        description="Port the MCP tool endpoint listens on. It must not be myVision's internal port.",
    )
    mcp_url: str = Field(
        default="",
        title="MCP URL",
        description="Full URL the harness reaches the MCP tool endpoint at. Defaults to http://127.0.0.1:<mcp_port>/mcp.",
    )
    model: ChatModelConfig | None = Field(
        default=None,
        title="Model override",
        description="Deprecated and ignored. Chat uses the model of the Generative AI provider that serves the chat role.",
        deprecated=True,
    )
    runtime: ChatRuntimeConfig | None = Field(
        default=None,
        title="Runtime parameters",
        description="Deprecated and ignored. Harness runs use the sidecar defaults.",
        deprecated=True,
    )

    @model_validator(mode="after")
    def validate_urls(self) -> Self:
        """Reject an enabled harness that cannot be reached."""
        if not self.enabled:
            return self

        url = self.url.strip()

        if not url:
            raise ValueError("chat.harness.url is required when the harness is enabled")

        if not url.startswith(("http://", "https://")):
            raise ValueError("chat.harness.url must start with http:// or https://")

        mcp_url = self.mcp_url.strip()

        if mcp_url and not mcp_url.startswith(("http://", "https://")):
            raise ValueError("chat.harness.mcp_url must start with http:// or https://")

        return self


class ChatSkillRuntimeConfig(FrigateBaseModel):
    """The executable skill runtime that carries process skills."""

    enabled: bool = Field(
        default=False,
        title="Enable the executable skill runtime",
        description="Start the skills that declare runtime capabilities as their own process and expose them to the agent as read-only chat tools. When off, no process skill is started and every skill stays a prompt skill.",
    )


class ChatSkillDeploymentConfig(FrigateBaseModel):
    """How the skill deployment tool installs and smoke tests a skill."""

    enabled: bool = Field(
        default=False,
        title="Enable skill deployment",
        description="Offer the deploy_skill tool to administrators. When off, the deployment entry is not exposed and a direct call is refused.",
    )
    allowed_sources: list[str] = Field(
        default_factory=list,
        title="Allowed dependency sources",
        description="Index URLs a skill may install its declared dependencies from, for example https://pypi.org/simple. Empty refuses every dependency installation.",
    )
    install_timeout_seconds: float = Field(
        default=300.0,
        gt=0.0,
        le=3600.0,
        title="Install timeout",
        description="Seconds the isolated dependency installation of one attempt may take before it fails.",
    )
    smoke_timeout_seconds: float = Field(
        default=30.0,
        gt=0.0,
        le=600.0,
        title="Smoke test timeout",
        description="Seconds the entry point of a skill has to become ready during its smoke test.",
    )
    retries: int = Field(
        default=1,
        ge=0,
        le=5,
        title="Deployment retries",
        description="How often a recoverable phase failure is retried before the deployment is rolled back.",
    )
    max_phase_events: int = Field(
        default=64,
        ge=1,
        le=512,
        title="Phase event limit",
        description="How many phase events one deployment may emit. Later events are dropped with a readable notice.",
    )

    @model_validator(mode="after")
    def validate_sources(self) -> Self:
        """Reject an allowed source that is not a plain index URL."""
        for source in self.allowed_sources:
            parts = urlsplit(source.strip())

            if (
                parts.scheme not in ("http", "https")
                or not parts.netloc
                or parts.username is not None
                or parts.password is not None
                or ".." in parts.path.split("/")
            ):
                raise ValueError(
                    "chat.skills.deployment.allowed_sources must only contain http "
                    "or https index URLs without credentials and without '..' "
                    "path segments"
                )

        return self


class ChatSkillsConfig(FrigateBaseModel):
    """Which of the installed agent skills a run may use."""

    enabled: list[str] = Field(
        default_factory=list,
        title="Enabled skills",
        description="Names of the skills a run may use. Empty allows every installed skill. A skill is a directory with a SKILL.md file, from the config directory's chat_skills folder or from the skills that ship with myVision.",
    )
    runtime: ChatSkillRuntimeConfig = Field(
        default_factory=ChatSkillRuntimeConfig,
        title="Executable skill runtime",
        description="Settings of the runtime that carries the skills which declare runtime capabilities.",
    )
    deployment: ChatSkillDeploymentConfig = Field(
        default_factory=ChatSkillDeploymentConfig,
        title="Skill deployment",
        description="Settings of the tool that deploys a skill: allowed dependency sources, timeouts, retries and the phase event limit.",
    )


class ChatArtifactsConfig(FrigateBaseModel):
    """Limits and retention for files produced by chat tools."""

    enabled: bool = Field(
        default=True,
        title="Enable chat artifacts",
        description="Allow chat tools to create downloadable files and show them in the chat preview panel.",
    )
    ttl_days: int = Field(
        default=30,
        ge=0,
        le=3650,
        title="Artifact retention",
        description="Days to keep a chat artifact after it was created. Set to 0 to keep artifacts indefinitely.",
    )
    max_per_conversation: int = Field(
        default=100,
        ge=1,
        le=10000,
        title="Artifacts per conversation",
        description="Maximum number of artifacts a single conversation may hold.",
    )
    max_total_mb: int = Field(
        default=200,
        ge=1,
        le=102400,
        title="Artifact storage per conversation",
        description="Maximum total size in megabytes of the artifacts a single conversation may hold.",
    )
    video_pending_timeout_minutes: int = Field(
        default=60,
        ge=1,
        le=10080,
        title="Video export timeout",
        description="Minutes to wait for an exported video before its artifact is marked as failed.",
    )


class ChatAttachmentsConfig(FrigateBaseModel):
    """Cleanup settings for uploaded chat media attachments."""

    cleanup_enabled: bool = Field(
        default=True,
        title="Background attachment cleanup",
        description="Periodically remove expired pending chat attachments and orphaned attachment files.",
    )
    cleanup_interval_minutes: int = Field(
        default=60,
        ge=1,
        le=1440,
        title="Attachment cleanup interval",
        description="Minutes between background chat attachment cleanup runs.",
    )


class ChatCameraTuningConfig(FrigateBaseModel):
    """Limits for camera tuning trials."""

    trial_timeout_minutes: int = Field(
        default=30,
        ge=1,
        le=240,
        title="Trial timeout",
        description="Minutes a camera tuning trial stays active before it is rolled back.",
    )


class ChatConfig(FrigateBaseModel):
    """Chat settings."""

    harness: ChatHarnessConfig = Field(
        default_factory=ChatHarnessConfig,
        title="Agent harness",
        description="Settings for the optional agent harness that plans and runs chat tools on its own.",
    )
    skills: ChatSkillsConfig = Field(
        default_factory=ChatSkillsConfig,
        title="Skills",
        description="Which agent skills a run may use.",
    )
    artifacts: ChatArtifactsConfig = Field(
        default_factory=ChatArtifactsConfig,
        title="Artifacts",
        description="Limits and retention for files produced by chat tools.",
    )
    attachments: ChatAttachmentsConfig = Field(
        default_factory=ChatAttachmentsConfig,
        title="Attachments",
        description="Cleanup settings for uploaded chat media attachments.",
    )
    camera_tuning: ChatCameraTuningConfig = Field(
        default_factory=ChatCameraTuningConfig,
        title="Camera tuning",
        description="Limits for temporary camera setting trials.",
    )
