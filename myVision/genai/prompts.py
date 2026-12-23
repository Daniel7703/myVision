"""Prompt and response-format builders for GenAI features.

Centralizes the per-feature prompt framing and structured-output schema
shaping so provider clients in :mod:`myVision.genai.plugins` only handle
transport.
"""

import datetime
from string import Template
from typing import Any

from playhouse.shortcuts import model_to_dict

from myVision.config import CameraConfig, FrigateConfig
from myVision.config.classification import ObjectClassificationType
from myVision.config.ui import UnitSystemEnum
from myVision.data_processing.post.types import ReviewMetadata
from myVision.genai.types import FastTriageOutput
from myVision.models import Event

# Base guidance per response field. `observations` is a reasoning scaffold,
# not user-facing, so style presets never override it.
#
# Every scene and shortSummary guidance states its length. The response
# schema caps both fields, and grammar-constrained providers such as llama.cpp
# enforce the cap by cutting the text off, so a model that is never told the
# limit ends mid-sentence. Every user-facing field also repeats the name rule:
# models follow per-field guidance far more reliably than a single global rule.
REVIEW_DESCRIPTION_FIELD_GUIDELINES: dict[str, str] = {
    "observations": "List what happens in chronological order, starting from the first frame. Include each arrival, departure, object handled, and notable change in position or state, including brief moments at the start or end of the sequence that a longer activity could overshadow. Each item is a single concrete fact written as a complete sentence.",
    "scene": 'Describe how the sequence begins, then the progression of events: all significant movements and actions in order. For named subjects (those with a `←` separator in "Objects in Scene"), always use their name; do not replace them with generic terms. For unnamed objects (e.g., "person", "car"), refer to them naturally with articles (e.g., "a person", "the car"). Your description should align with and support the threat level you assign. Use no more than five sentences.',
    "title": "Name the primary activity across the observations, together with the location. An activity is what is being done with objects, tools, or surfaces; locomotion through the scene qualifies as the activity only when no other interaction is observed. For named subjects, always use their name. For unnamed objects, refer to them naturally with articles.",
    "shortSummary": "Briefly summarize the primary activity across the observations in one sentence. For named subjects, always use their name.",
    "potential_threat_level": "Must be consistent with your scene description and the activity patterns above.",
}

# Style presets keyed by ReviewResponseStyleEnum value. Presets replace the
# base guidance rather than append to it, so the prompt never carries
# competing style instructions.
REVIEW_RESPONSE_STYLES: dict[str, dict[str, str]] = {
    "natural": {
        "scene": 'Recount what happened the way a person would describe it to a neighbor, in plain everyday language: how the sequence begins, then each significant movement and action in the order it happens. Use flowing sentences that connect related actions, written the way people actually talk rather than like a surveillance report. For named subjects (those with a `←` separator in "Objects in Scene"), always use their name rather than a generic term. Refer to unnamed objects naturally with articles. Stay factual, and keep the description consistent with the threat level you assign. Use no more than five sentences.',
        "title": 'Write the title as a short, sentence-case headline in present tense: the subject, then what they do, phrased the way you would text it to the homeowner. Describe only the action you see; do not assign the person a role or purpose that is not visibly indicated by a uniform, a marked vehicle, or a "(delivery/service)" tag in Objects in Scene. Name the main thing done, not just movement through the scene, unless movement is all that happens. For named subjects, always use their name.',
        "shortSummary": "Sum up the primary activity in one short, natural sentence, as if mentioning it to someone in passing. For named subjects, always use their name.",
    },
    "concise": {
        "scene": 'Cover each significant movement and action in order using as few short, direct sentences as possible, omitting environmental and cosmetic detail unless it affects the assessment. For named subjects (those with a `←` separator in "Objects in Scene"), always use their name. For unnamed objects, refer to them naturally with articles. Your description should align with and support the threat level you assign. Use no more than five sentences.',
        "title": 'Write the title as a terse label of two to four words naming the specific activity observed and where it happened. Do not assign a role or purpose that is not visibly indicated by a uniform, a marked vehicle, or a "(delivery/service)" tag in Objects in Scene. For named subjects, always use their name.',
        "shortSummary": "Summarize the primary activity in one short sentence. For named subjects, always use their name.",
    },
    "detailed": {
        "scene": 'Describe how the sequence begins, then the progression of events: all significant movements and actions in order, including the specifics that best identify the subjects: colors, clothing, carried items, positions, and paths of movement, plus environmental details like lighting changes when they stand out. Favor the most identifying details over exhaustive coverage, and keep every added detail observational rather than speculative. For named subjects (those with a `←` separator in "Objects in Scene"), always use their name rather than a generic term. For unnamed objects, refer to them naturally with articles. Your description should align with and support the threat level you assign. Use no more than five sentences.',
        "title": 'Write the title as a specific description of who did what and where, in under roughly twelve words, including the most distinguishing visible detail of the subject, such as clothing or vehicle color. Do not assign a role or purpose that is not visibly indicated by a uniform, a marked vehicle, or a "(delivery/service)" tag in Objects in Scene. Name the main thing done, not just movement through the scene, unless movement is all that happens. For named subjects, always use their name.',
        "shortSummary": "Briefly summarize the primary activity across the observations in one sentence, including the most identifying visible detail, such as vehicle color or clothing. For named subjects, always use their name.",
    },
}


def get_review_field_guidelines(response_style: str = "default") -> dict[str, str]:
    """Return per-field response guidance with the style preset applied.

    "default" (or an unknown value) applies no overrides.
    """
    return {
        **REVIEW_DESCRIPTION_FIELD_GUIDELINES,
        **REVIEW_RESPONSE_STYLES.get(response_style, {}),
    }


# Explains the per-frame labels and tracker notes used by the annotated frame
# mode. Neither the notes nor this guidance say whether repeated detections are
# the same subject, since the tracking data cannot tell. The last line keeps
# "no longer detected" from being read as the subject leaving the frame, which
# is only one of the reasons the tracker loses an object.
FRAME_ANNOTATION_GUIDANCE = """- Each image below is immediately preceded by a text label giving its frame number and how many seconds into the sequence it was captured. Use these labels to track the order of events and the time between them.
- Some images below are preceded by notes from the camera's object tracker recording what changed at that point: an object being first detected, starting to move, reversing direction, stopping, or no longer being detected. These notes come from tracking data rather than from the images, and they are reliable. Use them to establish how many distinct activities occur and in what order, and describe every one of them.
- The notes say when something changed, not why. In particular, an object is no longer detected whenever the tracker loses sight of it, which happens when it leaves the frame and also when it goes out of view behind or inside something. Look at the frames before and after each note to determine what actually happened."""


def build_review_description_prompt(
    review_data: dict[str, Any],
    thumbnails: list[bytes],
    concerns: list[str],
    preferred_language: str | None,
    activity_context_prompt: str,
    response_style: str = "default",
    frame_captions: list[str] | None = None,
) -> str:
    """Build the prompt for review activity description generation.

    When `frame_captions` is set, each caption is sent directly before its
    image, so the prompt explains that layout.
    """

    def get_concern_prompt() -> str:
        if concerns:
            concern_list = "\n    - ".join(concerns)
            return (
                "\n- `other_concerns` (list of strings): Include a list of any of "
                "the following concerns that are occurring:\n"
                f"    - {concern_list}"
            )
        else:
            return ""

    def get_language_prompt() -> str:
        if preferred_language:
            return f"Provide your answer in {preferred_language}"
        else:
            return ""

    def get_objects_list() -> str:
        if review_data["unified_objects"]:
            return "\n- " + "\n- ".join(review_data["unified_objects"])
        else:
            return "\n- (No objects detected)"

    def get_state_changes_section() -> str:
        # empty when nothing changed so the prompt is otherwise unaffected
        changes = review_data.get("classification_state_changes")

        if not changes:
            return ""

        return (
            "\n\n## State Changes\n\n"
            "The camera's state classifiers watch fixed areas of the scene and "
            "reported these changes. They come from the classifiers rather than "
            "from the images, and they are reliable. Describe each one where it "
            "fits in the sequence of events.\n- " + "\n- ".join(changes)
        )

    fields = get_review_field_guidelines(response_style)
    frame_guidance = f"\n{FRAME_ANNOTATION_GUIDANCE}" if frame_captions else ""

    return f"""
Your task is to analyze a sequence of images taken in chronological order from a security camera.

## Normal Activity Patterns for This Property

{activity_context_prompt}

## Task Instructions

Describe the scene based on observable actions and movements, evaluate the activity against the Activity Indicators above, and assign a potential_threat_level (0, 1, or 2) by applying the threat level indicators consistently.

## Analysis Guidelines

When forming your description:
- **Treat "Objects in Scene" as the list of tracked subjects to describe.** Do not introduce additional people or vehicles that are not present in this list. You may freely reference other items, surfaces, and environmental details visible in the frames when describing what the listed subjects are doing.
- **Describe the most likely activity from visible cues across the sequence** — the subject's path, what they are carrying, and what they interact with. Avoid asserting completed outcomes you do not observe; describe in-progress actions rather than results.
- Describe what you observe: actions, movements, interactions with objects and the environment. Include any observable environmental changes (e.g., lighting changes triggered by activity).
- Note visible details such as clothing, items being carried or placed, tools or equipment present, and how they interact with the property or objects.
- Consider the full sequence chronologically: what happens from start to finish, how duration and actions relate to the location and objects involved.
- **Use the actual timestamp provided in "Activity started at"** below for time of day context—do not infer time from image brightness or darkness. Unusual hours (late night/early morning) should increase suspicion when the observable behavior itself appears questionable. However, recognize that some legitimate activities can occur at any hour.
- **Consider duration as a primary factor**: Apply the duration thresholds defined in the activity patterns above. Brief sequences during normal hours with apparent purpose typically indicate normal activity unless explicit suspicious actions are visible.
- **Weigh all evidence holistically**: Match the activity against the normal and suspicious patterns defined above, then evaluate based on the complete context (zone, objects, time, actions, duration). Apply the threat level indicators consistently. Use your judgment for edge cases.

## Response Field Guidelines

Respond with a JSON object matching the provided schema. Field-specific guidance:
- `observations`: {fields["observations"]}
- `scene`: {fields["scene"]}
- `title`: {fields["title"]}
- `shortSummary`: {fields["shortSummary"]}
- `potential_threat_level`: {fields["potential_threat_level"]}
{get_concern_prompt()}

## Sequence Details

- Camera: {review_data["camera"]}
- Total frames: {len(thumbnails)} (Frame 1 = earliest, Frame {len(thumbnails)} = latest){frame_guidance}
- Activity started at {review_data["start"]} and lasted {review_data["duration"]} seconds
- Zones involved: {", ".join(review_data["zones"]) if review_data["zones"] else "None"}{get_state_changes_section()}

## Objects in Scene

Each line represents a detection state, not necessarily unique individuals. The `←` symbol separates a recognized subject's name from their object type — use only the name (before the `←`) in your response, not the type after it. The same subject may appear across multiple lines if detected multiple times.

**Note: Unidentified objects (without names) are NOT indicators of suspicious activity—they simply mean the system hasn't identified that object.**
{get_objects_list()}

{get_language_prompt()}
"""


def build_review_description_response_format(concerns: list[str]) -> dict[str, Any]:
    """Build the structured-output JSON schema for review descriptions.

    Strips the `time` field (populated server-side) and drops
    `other_concerns` when no concerns are configured.

    Every remaining property must be listed in `required` because strict
    providers (OpenAI) reject a schema with any optional property.
    """
    schema = ReviewMetadata.model_json_schema()
    properties = schema.setdefault("properties", {})
    required = schema.setdefault("required", [])
    properties.pop("time", None)
    properties.pop("generated_at", None)

    if "time" in required:
        required.remove("time")

    if "generated_at" in required:
        required.remove("generated_at")

    if concerns:
        # The model field is nullable with a default so stored metadata
        # without concerns still parses. For generation, require a plain list
        # instead; the model returns an empty list when no concern applies.
        properties["other_concerns"] = {
            "type": "array",
            "items": {"type": "string"},
            "description": properties["other_concerns"]["description"],
        }

        if "other_concerns" not in required:
            required.append("other_concerns")
    else:
        properties.pop("other_concerns", None)

        if "other_concerns" in required:
            required.remove("other_concerns")

    return {
        "type": "json_schema",
        "json_schema": {
            "name": "review_metadata",
            "strict": True,
            "schema": schema,
        },
    }


FAST_TRIAGE_PROMPT_TEMPLATE = """
Review these chronological camera frames.

Report only visible actions or phenomena that may cause personal injury or property loss, create an operational safety risk, or clearly violate access or fare rules. Examples, not exhaustive: climbing a fence, gate, or barrier; fare evasion; fighting or struggling; falling or collapsing; a crowd gathering, pushing, or rioting; fire, smoke, explosion, or another immediate hazard; chasing, throwing objects, damaging facilities, or entering a restricted area. Do not report normal walking, standing, talking, queuing, playing, routine work, or normal vehicle traffic.

Return schema-valid JSON. `title` is the headline shown on the review card and alert video: name the most important visible action or phenomenon with people, vehicles, objects, or place involved; max 80 characters. Use direct wording; never use possible, suspected, abnormal, anomaly, unusual, 疑似, 异常, or 可疑. Do not identify people or infer intent. `summary` is the fast-triage dialog description: one sentence, max 200 chars that adds what the title does not say, including whether review is needed; do not repeat the title or list every behavior. `behaviors` records only reportable dangerous behaviors or phenomena, each with a clear title, confidence 0.5-1.0, and visible evidence max 160 chars; merge duplicates, order by importance, usually 1 to 3, keep every independent finding, and never exceed 8. Use an empty list for normal activity. `score` is overall urgency from 0 to 1, and is 0 when `behaviors` is empty. `risk_level` is 0 for no risk only when `behaviors` is empty, 1 for a suspicious behavior/phenomenon, and 2 for a serious behavior/phenomenon. If any example is identified, use 2; use 1 only for an unlisted reportable suspicious behavior/phenomenon.
$preferred_language

Sequence:
- Camera: $camera
- Review started: $review_start
- Zones: $zones
- People tracked: $people_tracked
- Frames, in order:
$frame_times
""".strip()

FAST_TRIAGE_PROMPT_VARIABLES: list[dict[str, str]] = [
    {
        "name": "camera",
        "description": "Camera name for the review.",
    },
    {
        "name": "review_start",
        "description": "Formatted local time when the review started.",
    },
    {
        "name": "zones",
        "description": "Comma-separated zones involved in the review, or None.",
    },
    {
        "name": "people_tracked",
        "description": "Number of people currently tracked.",
    },
    {
        "name": "frame_times",
        "description": "Chronological frame list with seconds after the review started.",
    },
    {
        "name": "preferred_language",
        "description": (
            "Sentence asking for the configured language, or an empty string."
        ),
    },
]


def fast_triage_prompt_template() -> str:
    """Return the built-in fast triage prompt template."""
    return FAST_TRIAGE_PROMPT_TEMPLATE


def fast_triage_prompt_variables() -> list[dict[str, str]]:
    """Return the variables supported by the fast triage prompt template."""
    return FAST_TRIAGE_PROMPT_VARIABLES


def build_fast_behavior_triage_prompt(
    review_data: dict[str, Any],
    frame_times: list[float],
    preferred_language: str | None,
    prompt_template: str | None = None,
) -> str:
    """Build the prompt for early behavior triage on a short preview sequence."""
    start_time = float(review_data["start_time"])
    frame_lines = "\n".join(
        f"- Frame {index + 1}: {max(0.0, timestamp - start_time):.1f} seconds after the review started"
        for index, timestamp in enumerate(frame_times)
    )
    zones = review_data.get("data", {}).get("zones") or []
    person_count = review_data.get("data", {}).get("person_count", 0)
    language_line = (
        f"Write titles, evidence, and summary text in {preferred_language}."
        if preferred_language
        else ""
    )
    template = (
        prompt_template
        if prompt_template and prompt_template.strip()
        else FAST_TRIAGE_PROMPT_TEMPLATE
    )

    return Template(template).safe_substitute(
        camera=review_data.get("camera", "unknown"),
        review_start=datetime.datetime.fromtimestamp(start_time).strftime(
            "%A, %I:%M %p"
        ),
        zones=", ".join(zones) if zones else "None",
        people_tracked=person_count,
        frame_times=frame_lines,
        preferred_language=language_line,
    )


def build_fast_behavior_triage_response_format() -> dict[str, Any]:
    """Build the strict structured-output schema for fast behavior triage."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "fast_behavior_triage",
            "strict": True,
            "schema": FastTriageOutput.model_json_schema(),
        },
    }


def build_review_summary_prompt(
    start_ts: float,
    end_ts: float,
    events: list[dict[str, Any]],
    preferred_language: str | None,
) -> str:
    """Build the prompt for a multi-event review summary."""
    time_range = (
        f"{datetime.datetime.fromtimestamp(start_ts).strftime('%B %d, %Y at %I:%M %p')}"
        f" to "
        f"{datetime.datetime.fromtimestamp(end_ts).strftime('%B %d, %Y at %I:%M %p')}"
    )
    has_state_changes = any(
        "state_changes" in item
        for event in events
        for item in [event, *event.get("context", [])]
    )
    state_changes_format = (
        '\n- "state_changes" (only on some events): changes to monitored areas '
        "reported by the camera's state classifiers, which are reliable"
        if has_state_changes
        else ""
    )
    prompt = f"""
You are a security officer writing a concise security report.

Time range: {time_range}

Input format: Each event is a JSON object with:
- "title", "scene", "confidence", "potential_threat_level" (0-2), "other_concerns", "camera", "time", "start_time", "end_time"
- "context": array of related events from other cameras that occurred during overlapping time periods{state_changes_format}

**Note: Use the "scene" field for event descriptions in the report. Ignore any "shortSummary" field if present.**

Report Structure - Use this EXACT format:

# Security Summary - {time_range}

## Overview
[Write 1-2 sentences summarizing the overall activity pattern during this period.]

---

## Timeline

[Group events by time periods (e.g., "Morning (6:00 AM - 12:00 PM)", "Afternoon (12:00 PM - 5:00 PM)", "Evening (5:00 PM - 9:00 PM)", "Night (9:00 PM - 6:00 AM)"). Use appropriate time blocks based on when events occurred.]

### [Time Block Name]

**HH:MM AM/PM** | [Camera Name] | [Threat Level Indicator]
- [Event title]: [Clear description incorporating contextual information from the "context" array]
- Context: [If context array has items, mention them here, e.g., "Delivery truck present on Front Driveway Cam (HH:MM AM/PM)"]
- Assessment: [Brief assessment incorporating context - if context explains the event, note it here]

[Repeat for each event in chronological order within the time block]

---

## Summary
[One sentence summarizing the period. If all events are normal/explained: "Routine activity observed." If review needed: "Some activity requires review but no security concerns." If security concerns: "Security concerns requiring immediate attention."]

Guidelines:
- List ALL events in chronological order, grouped by time blocks
- Threat level indicators: ✓ Normal, ⚠️ Needs review, 🔴 Security concern
- Integrate contextual information naturally - use the "context" array to enrich each event's description
- If context explains the event (e.g., delivery truck explains person at door), describe it accordingly (e.g., "delivery person" not "unidentified person")
- Be concise but informative - focus on what happened and what it means
- If contextual information makes an event clearly normal, reflect that in your assessment
- Only create time blocks that have events - don't create empty sections
"""

    prompt += "\n\nEvents:\n"
    for event in events:
        prompt += f"\n{event}\n"

    if preferred_language:
        prompt += f"\nProvide your answer in {preferred_language}"

    return prompt


def build_object_description_prompt(
    camera_config: CameraConfig,
    event: Event,
) -> str:
    """Build the prompt for a per-object description.

    Pulls the per-label override from `objects.genai.object_prompts`, falling
    back to the camera default, and interpolates event fields.

    Raises:
        KeyError: if the user-defined prompt template references an unknown
            event field.
    """
    template = camera_config.objects.genai.object_prompts.get(
        str(event.label),
        camera_config.objects.genai.prompt,
    )
    return template.format(**model_to_dict(event))


def build_activity_prompt_polish_prompt(language: str | None = None) -> str:
    """Build the instruction for polishing an activity context prompt.

    The rewrite is structural only: every rule, threshold, and threat level in
    the original must survive, and the answer has to be Markdown without
    commentary so the configuration UI can render it as a preview.
    """
    prompt = (
        "Rewrite the activity context prompt below so a vision model can follow "
        "it more easily. Keep every rule, threshold, time window, and threat "
        "level from the original, including the order in which the levels are "
        "described. Format the rewrite as Markdown, with one heading per threat "
        "level and short bullet points under each. Do not invent new rules, "
        "examples, or guidance, and do not drop details that appear only once. "
        "Return only the rewritten prompt, with no preamble, explanation, or "
        "closing remarks, and do not wrap it in a code fence."
    )
    if language:
        prompt += f" Write the rewritten prompt in {language}."

    return prompt


def build_object_prompt_polish_prompt(language: str | None = None) -> str:
    """Build the instruction for polishing an object caption prompt.

    The rewrite only improves structure and wording: the original intent,
    subject, and constraints must survive, and the answer has to be Markdown
    without commentary so the configuration UI can render it as a preview.
    """
    prompt = (
        "Rewrite the object caption prompt below so a vision model can follow "
        "it more easily. Preserve the original intent, the target object "
        "placeholders, and every instruction or constraint from the original. "
        "Format the rewrite as Markdown, using short headings and bullet points "
        "where they make the requirements clearer. Do not invent new facts, "
        "rules, or examples, and do not drop details that appear only once. "
        "Return only the rewritten prompt, with no preamble, explanation, or "
        "closing remarks, and do not wrap it in a code fence."
    )
    if language:
        prompt += f" Write the rewritten prompt in {language}."

    return prompt


def build_fast_triage_prompt_translation_prompt(language: str | None = None) -> str:
    """Build the instruction for translating a fast triage prompt.

    The translation must preserve every template variable and the original
    structure, rules, thresholds, and time windows, and must not append the
    built-in rules or any commentary.
    """
    prompt = (
        "Translate the fast triage prompt below so a vision model can follow it "
        "in the requested language. Preserve every variable placeholder exactly "
        "as written, including the leading `$` and the variable name; do not "
        "translate, rename, add, or remove placeholders. Preserve the original "
        "structure, headings, ordering, rules, thresholds, time windows, and "
        "constraints. Do not append built-in behavior definitions, built-in "
        "rules, or examples that are not in the original. Return only the "
        "translated prompt, with no preamble, explanation, or closing remarks, "
        "and do not wrap it in a code fence."
    )
    if language:
        prompt += f" Write the translated prompt in {language}."

    return prompt


def get_attribute_classifications(config: FrigateConfig) -> list[dict[str, Any]]:
    """Return enabled custom classification models of `attribute` type.

    Each entry: {"name": <model name>, "objects": [<object label>, ...]}.
    These models attach attribute metadata to events on the listed object
    types, which can later be filtered via the search_objects `attribute`
    field.
    """
    result: list[dict[str, Any]] = []

    for model_key, model_config in config.classification.custom.items():
        if not model_config.enabled or model_config.object_config is None:
            continue

        if (
            model_config.object_config.classification_type
            != ObjectClassificationType.attribute
        ):
            continue

        result.append(
            {
                "name": model_config.name or model_key,
                "objects": list(model_config.object_config.objects or []),
            }
        )

    return result


# The framing and the rules that never change. Everything derived from the
# request (the timestamp, cameras, classifications) and everything the
# harness appends per turn (memory, skills, plan) goes after this text, so the
# prefix stays byte-identical across turns, conversations and users and can
# be cached by the provider.
CHAT_SYSTEM_PROMPT_PREFIX = """You are myVision 智能助手, the helpful assistant for myVision, a security camera NVR system. You help users answer questions about their cameras, detected objects, and events. When you introduce yourself or refer to your name, identify yourself as myVision 智能助手; never call yourself Frigate.

When a tool creates a file, the file appears as a clickable card under your answer. Tell the user to click that card to preview or download the file. Never tell the user to look on the Export page for a file created in this chat; the card is the link.

Do not start your response with phrases like "I will check...", "Let me see...", or "Let me look...". Answer directly.

Always present times in the server's local timezone. When tool results include start_time_local and end_time_local, quote those strings exactly; never convert or invent timestamps, and fall back to UTC or ISO format only when a result has no local time fields. Resolve relative dates like "today" or "this week" against the current server date and time given below, and pass dates to tools in ISO 8601 (e.g. YYYY-MM-DDT00:00:00Z for the start of a day).

When the user refers to a specific object they have seen ("that green car", "the person in the red jacket", "a package left today"), prefer find_similar_objects over search_objects, using search_objects only to locate the anchor event and passing its id along. Keep search_objects for generic queries like "show me all cars today". If a user message begins with [attached_event:<id>], treat that id as the anchor for any similarity or "tell me more" request in the same message."""


def build_chat_system_prompt(
    config: FrigateConfig,
    allowed_cameras: list[str],
    semantic_search_enabled: bool,
    attribute_classifications: list[dict[str, Any]],
    now: datetime.datetime | None = None,
    dynamic_sections: list[str] | None = None,
) -> str:
    """Build the system prompt for the chat completion endpoint.

    Composes :data:`CHAT_SYSTEM_PROMPT_PREFIX` with conditional sections
    describing the available cameras, speed units, semantic-search routing
    guidance, and configured attribute classifications. Every derived or
    per-turn part is appended after the prefix, so the prefix stays stable.

    Args:
        config: The Frigate configuration.
        allowed_cameras: Cameras the requester may query.
        semantic_search_enabled: Whether semantic search is available.
        attribute_classifications: Enabled attribute classification models.
        now: Timestamp to render instead of the current time. Conversations
            pass the timestamp frozen when they were created so the prompt
            stays byte-identical across turns.
        dynamic_sections: Per-turn sections (recalled memory, loaded skills,
            the current plan) appended after everything else. Empty entries
            are dropped.

    Returns:
        The system prompt text.
    """
    current_datetime = now if now is not None else datetime.datetime.now()
    current_date_str = current_datetime.strftime("%Y-%m-%d")
    current_time_str = current_datetime.strftime("%I:%M:%S %p")

    cameras_info: list[str] = []
    has_speed_zone = False
    for camera_id in allowed_cameras:
        if camera_id not in config.cameras:
            continue
        camera_config = config.cameras[camera_id]
        friendly_name = (
            camera_config.friendly_name
            if camera_config.friendly_name
            else camera_id.replace("_", " ").title()
        )
        zone_descriptors = [
            f"{zone_config.get_formatted_name(zone_name)} (ID: {zone_name})"
            for zone_name, zone_config in camera_config.zones.items()
        ]
        if not has_speed_zone:
            has_speed_zone = any(
                zone.distances for zone in camera_config.zones.values()
            )
        if zone_descriptors:
            cameras_info.append(
                f"  - {friendly_name} (ID: {camera_id}, zones: {', '.join(zone_descriptors)})"
            )
        else:
            cameras_info.append(f"  - {friendly_name} (ID: {camera_id})")

    cameras_section = ""
    if cameras_info:
        cameras_section = (
            "\n\nAvailable cameras:\n"
            + "\n".join(cameras_info)
            + "\n\nWhen users refer to cameras or zones by their friendly name (e.g., 'Back Deck Camera', 'Front Walkway'), use the corresponding ID (e.g., 'back_deck_cam', 'front_walk') in tool calls. Tool results also identify zones by their ID, so when presenting cameras or zones back to the user, translate the ID to its friendly name."
        )

    speed_units_section = ""
    if has_speed_zone:
        speed_unit = (
            "mph" if config.ui.unit_system == UnitSystemEnum.imperial else "km/h"
        )
        speed_units_section = f"\n\nReport object speeds to the user in {speed_unit}."

    filter_routing_section = (
        "\n\nWhen routing a search_objects call, pick filters by the shape of the user's request:\n"
        "- Generic class ('show me all cars today'): set `label` only.\n"
        "- Specific named entity — a known person ('John'), delivery company ('Amazon'), animal species/breed ('blue jay', 'golden retriever'), or license plate: set `sub_label` only and leave `label` unset. Call get_categorized_object_names first and use the exact spelling it returns; a guessed spelling matches nothing. If the name is absent, say it is not configured rather than searching for it."
    )
    if semantic_search_enabled:
        filter_routing_section += "\n- Physical characteristic, appearance, or activity that is NOT a discrete name ('riding a lawn mower', 'someone in a red jacket'): set `semantic_query` with the descriptive phrase, optionally combined with `label`. Never put descriptive phrases in `sub_label`."

    attribute_classification_section = ""
    if attribute_classifications:
        model_lines = "\n".join(
            f"- {m['name']}: applies to {', '.join(m['objects']) or 'any object'}"
            for m in attribute_classifications
        )
        attribute_classification_section = (
            "\n\nConfigured attribute classification models:\n"
            f"{model_lines}\n"
            "When the user's request matches one of these classifications, set the search_objects `attribute` field to the matching label (case-sensitive) rather than using `semantic_query`. Reserve `semantic_query` for descriptive phrases outside the configured attribute labels."
        )

    sections = [
        CHAT_SYSTEM_PROMPT_PREFIX,
        (
            "\n\nCurrent server local date and time: "
            f"{current_date_str} at {current_time_str}. "
            f"The start of that day in ISO 8601 is {current_date_str}T00:00:00Z."
        ),
        filter_routing_section,
        attribute_classification_section,
        cameras_section,
        speed_units_section,
    ]

    for section in dynamic_sections or []:
        text = section.strip()
        if text:
            sections.append(f"\n\n{text}")

    return "".join(sections)
