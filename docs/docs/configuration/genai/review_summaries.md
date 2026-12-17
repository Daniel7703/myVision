---
id: genai_review
title: Review Summaries
---

import ConfigTabs from "@site/src/components/ConfigTabs";
import TabItem from "@theme/TabItem";
import NavPath from "@site/src/components/NavPath";

Generative AI can be used to automatically generate structured summaries of review items. These summaries will show up in Frigate's native notifications as well as in the UI. Generative AI can also be used to take a collection of summaries over a period of time and provide a report, which may be useful to get a quick report of everything that happened while out for some amount of time.

Requests for a summary are requested automatically to your AI provider for alert review items when the activity has ended, they can also be optionally enabled for detections as well.

Generative AI review summaries can also be toggled dynamically for a [camera via MQTT](/integrations/mqtt#frigatecamera_namereview_descriptionsset).

## Review Summary Usage and Best Practices

Review summaries provide structured JSON responses that are saved for each review item:

```
- `title` (string): A concise, direct title that describes the purpose or overall action (e.g., "Person taking out trash", "Joe walking dog").
- `scene` (string): A narrative description of what happens across the sequence from start to finish, including setting, detected objects, and their observable actions.
- `shortSummary` (string): A brief 2-sentence summary of the scene, suitable for notifications. This is a condensed version of the scene description.
- `confidence` (float): 0-1 confidence in the analysis. Higher confidence when objects/actions are clearly visible and context is unambiguous.
- `other_concerns` (list): List of user-defined concerns that may need additional investigation.
- `potential_threat_level` (integer): 0, 1, or 2 as defined below.
```

This will show in multiple places in the UI to give additional context about each activity, and allow viewing more details when extra attention is required. Frigate's built in notifications will automatically show the title and `shortSummary` when the data is available, while the full `scene` description is available in the UI for detailed review.

### Defining Typical Activity

Each installation and even camera can have different parameters for what is considered suspicious activity. Frigate ships a set of activity scenes for common settings, and each camera can select the scene that matches what it observes. It is important that the context is not overly specific, as it can sway the output of the response.

#### Built-in Activity Scenes

| Name | Intended scene | Default concerns |
| --- | --- | --- |
| `residential_exterior` | Homes, driveways, porches, yards | none |
| `indoor_office` | Offices, coworking spaces, workstations | 3 |
| `indoor_home` | Inside a home: rooms, hallways, entryways | 3 |
| `retail` | Shops, shelves, checkout areas | 3 |
| `parking_lot` | Vehicle areas, garages, driveways | 3 |
| `warehouse` | Storage, loading docks, restricted areas | 3 |
| `subway_station` | Subway platforms, gates, passages, track areas | 4 |
| `plaza` | Public squares, pedestrian areas, gathering spaces | 3 |
| `road_traffic` | Highways, arterial roads, continuous vehicle flow | 3 |
| `generic` | Any scene, without assumptions | none |

Each template defines what counts as normal, suspicious, and critical activity for that scene, and some templates also provide default concerns. Those default concerns are only used when `additional_concerns` is empty, and they are what allows review reports to surface more than threats.

GenAI review describes what happened in a review item, while [flow counting](/configuration/flow_counting) measures how many people or vehicles crossed a line. The `plaza` and `road_traffic` scenes pair well with counting lines on the same camera: the scene gives the model context for crowds, congestion, and suspicious behavior, and the line counts provide the volume over time.

To select a template:

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Global configuration > Review" />.

- Set **GenAI config > Activity scene** to the scene that matches what the camera observes

</TabItem>
<TabItem value="yaml">

```yaml
review:
  genai:
    activity_context: indoor_office
```

</TabItem>
</ConfigTabs>

#### Using different contexts per camera

`activity_context` can be set globally and overridden per camera, so a single Frigate instance can cover several scenes at once:

```yaml
review:
  genai:
    activity_context: generic

cameras:
  driveway:
    ffmpeg: ...
    review:
      genai:
        activity_context: residential_exterior
  office:
    ffmpeg: ...
    review:
      genai:
        activity_context: indoor_office
```

A camera that selects its own template does not inherit a custom `activity_context_prompt` that was defined globally, because a custom prompt always takes precedence over the selected template.

#### Using custom activity context text

Set `activity_context_prompt` to replace the selected template with your own text. It takes precedence over `activity_context` when both are set:

```yaml
review:
  genai:
    activity_context_prompt: |
      This camera overlooks a shared office kitchen. Normal activity is ...
```

#### Defining your own templates

`activity_context_templates` registers your own named templates as a name to prompt text mapping. Built-in names take precedence, so custom names cannot replace them:

```yaml
review:
  genai:
    activity_context: office_kitchen
    activity_context_templates:
      office_kitchen: |
        ### Normal Activity Indicators (Level 0)
        - Employees preparing food or drinks during working hours
        ...
```

An unknown template name fails at startup with an error that lists the available names, so a typo is caught before review descriptions are generated.

In the configuration UI, **GenAI config > Activity scene** is a list instead of a free-text field. A name typed into **Custom activity scenes** appears in that list immediately, before the section is saved, so a new scene can be selected as soon as it is defined. Built-in template names are translated to the interface language, while custom names are shown as written.

Selecting a scene fills **GenAI config > Activity context prompt** with that scene's prompt text, so the section shows the exact text sent to the model and it can be edited afterwards. When the field already contains text, Frigate asks for confirmation before replacing it. A scene name without prompt text leaves the field unchanged and reports that the scene has no prompt defined.

The prompt field includes a **Polish** icon button (aligned with the field title) that rewrites the current text into structured Markdown in the interface language. The request sends the language's English name (for example `Simplified Chinese`) rather than the UI language code, so the value matches how `preferred_language` is stored and stays stable across browsers. The result appears in a read-only preview first, and only **Apply** writes it back. Polishing uses the `chat` role. While the available roles load, the button stays disabled and explains that model information is loading. If loading the roles fails, clicking the button reports the failure with a **Retry** action instead of claiming that no chat role is assigned. When the roles load and no chat role exists, the button asks you to assign a model to the chat role.

**Custom activity scenes** sit at the bottom of the GenAI section, after **Additional concerns**, so the prompt field and concerns stay next to the scene list that drives them.

<details>
  <summary>Default Activity Context Prompt (residential_exterior)</summary>

```yaml
review:
  genai:
    activity_context_prompt: |
      ### Normal Activity Indicators (Level 0)
      - Known/verified people in any zone at any time
      - People with pets in residential areas
      - Deliveries or services during daytime/evening (6 AM - 10 PM): carrying packages to doors/porches, placing items, leaving
      - Services/maintenance workers with visible tools, uniforms, or service vehicles during daytime
      - Activity confined to public areas only (sidewalks, streets) without entering property at any time

      ### Suspicious Activity Indicators (Level 1)
      - **Testing or attempting to open doors/windows/handles on vehicles or buildings** — ALWAYS Level 1 regardless of time or duration
      - **Unidentified person in private areas (driveways, near vehicles/buildings) during late night/early morning (11 PM - 5 AM)** — ALWAYS Level 1 regardless of activity or duration
      - Taking items that don't belong to them (packages, objects from porches/driveways)
      - Climbing or jumping fences/barriers to access property
      - Attempting to conceal actions or items from view
      - Prolonged loitering: remaining in same area without visible purpose throughout most of the sequence

      ### Critical Threat Indicators (Level 2)
      - Holding break-in tools (crowbars, pry bars, bolt cutters)
      - Weapons visible (guns, knives, bats used aggressively)
      - Forced entry in progress
      - Physical aggression or violence
      - Active property damage or theft in progress

      ### Assessment Guidance
      Evaluate in this order:

      1. **If person is verified/known** → Level 0 regardless of time or activity
      2. **If person is unidentified:**
        - Check time: If late night/early morning (11 PM - 5 AM) AND in private areas (driveways, near vehicles/buildings) → Level 1
        - Check actions: If testing doors/handles, taking items, climbing → Level 1
        - Otherwise, if daytime/evening (6 AM - 10 PM) with clear legitimate purpose (delivery, service worker) → Level 0
      3. **Escalate to Level 2 if:** Weapons, break-in tools, forced entry in progress, violence, or active property damage visible (escalates from Level 0 or 1)

      The mere presence of an unidentified person in private areas during late night hours is inherently suspicious and warrants human review, regardless of what activity they appear to be doing or how brief the sequence is.
```

</details>

### Image Source

By default, review summaries use preview images (cached preview frames) which have a lower resolution but use fewer tokens per image. For better image quality and more detailed analysis, configure Frigate to extract frames directly from recordings at a higher resolution.

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Global configuration > Review" />.

- Set **GenAI config > Enable GenAI descriptions** to on
- Set **GenAI config > Review image source** to `recordings` (default is `preview`)

</TabItem>
<TabItem value="yaml">

```yaml
review:
  genai:
    enabled: true
    # highlight-next-line
    image_source: recordings # Options: "preview" (default) or "recordings"
```

</TabItem>
</ConfigTabs>

When using `recordings`, frames are extracted at 480px height while maintaining the camera's original aspect ratio, providing better detail for the LLM while being mindful of context window size. This is particularly useful for scenarios where fine details matter, such as identifying license plates, reading text, or analyzing distant objects.

The number of frames sent to the LLM is dynamically calculated based on:

- Your LLM provider's context window size
- The camera's resolution and aspect ratio (ultrawide cameras like 32:9 use more tokens per image)
- The image source (recordings use more tokens than preview images)

Frame counts are automatically optimized to use ~98% of the available context window while capping at 20 frames maximum to ensure reasonable inference times. Note that using recordings will:

- Provide higher quality images to the LLM (480p vs 180p preview images)
- Use more tokens per image due to higher resolution
- Result in fewer frames being sent for ultrawide cameras due to larger image size
- Require that recordings are enabled for the camera

If recordings are not available for a given time period, the system will automatically fall back to using preview frames.

### Additional Concerns

Along with the concern of suspicious activity or immediate threat, you may have concerns such as animals in your garden or a gate being left open. Configure these concerns so that review summaries will make note of them if the activity requires additional review. In the configuration UI this section follows **GenAI config > Activity context prompt**.

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Global configuration > Review" />.

- Set **GenAI config > Additional concerns** to a list of your concerns (e.g., `animals in the garden`)

</TabItem>
<TabItem value="yaml">

```yaml {4,5}
review:
  genai:
    enabled: true
    additional_concerns:
      - animals in the garden
```

</TabItem>
</ConfigTabs>

### Preferred Language

By default, review summaries are generated in English. Configure Frigate to generate summaries in your preferred language by setting the `preferred_language` option.

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Global configuration > Review" />.

- Select **GenAI config > Preferred language** from the language list. The options match the languages available in the Frigate UI settings, and their labels follow the current interface language. The saved value is the English language name (e.g., `Spanish`) so it can be passed to the model directly.
- Values written directly in YAML are still accepted. A saved value that is not in the list stays selectable and is never rewritten automatically.

</TabItem>
<TabItem value="yaml">

```yaml {4}
review:
  genai:
    enabled: true
    preferred_language: Spanish
```

</TabItem>
</ConfigTabs>

### Frame Mode

Review items are sent to the model as a sequence of still frames. Some models follow that sequence well on their own; others lose track of activity that repeats or reverses, and describe a single trip when the subject actually made several. The `frame_mode` option controls how those frames are presented.

- `frames` (default): the prompt followed by the frames, exactly as earlier versions of Frigate sent them.
- `annotated_frames`: each frame is preceded by its frame number and elapsed time, along with notes describing what the object tracker recorded at that moment, such as an object being first detected, starting to move, turning around, stopping, or no longer being detected.

The notes come from tracking data rather than from the images, so they describe activity the model may not have picked up on its own. In testing with a person carrying three waste bins to the curb one at a time, `gemma4` described a single trip on every attempt with `frames`, and consistently described multiple trips with `annotated_frames`. Models that already handle these sequences well, such as the `qwen3-vl` family, gain little and should stay on `frames`.

Changes reported by [state classification](/configuration/custom_classification/state_classification#review-items) models during the review item are listed in the prompt in both modes. `annotated_frames` also notes each change before the frame where it happened.

Annotated mode also caps the number of frames, since the notes already establish the order of events and extra near-duplicate frames tend to crowd out the middle of a clip. Longer review items are sampled more sparsely as a result, and typically use fewer tokens than `frames` mode for the same item.

:::note

Annotated mode needs tracking data for the review item. If none is available, Frigate falls back to sending plain frames for that item.

:::

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Global configuration > Review" />.

- Set **GenAI config > Frame mode** to the desired mode (e.g., `annotated_frames`)

</TabItem>
<TabItem value="yaml">

```yaml {4}
review:
  genai:
    enabled: true
    frame_mode: annotated_frames
```

</TabItem>
</ConfigTabs>

### Response Style

Different models respond to the built-in prompt with very different writing styles: some produce natural narration while others sound short and mechanical. The `response_style` option selects a writing style preset that rewords the prompt's instructions for the user-facing fields (the title, short summary, and scene description). Presets replace those instructions rather than adding extra ones, so the model never receives competing style directions.

Available presets:

- `default`: The built-in prompt, unchanged. This already reads like a neutral security report.
- `natural`: Plain, everyday narration with flowing sentences and sentence-style headline titles. Useful when a model's output sounds robotic.
- `concise`: As brief as possible while still covering each significant action, with terse two-to-four word titles.
- `detailed`: Thorough descriptions and titles that include the most identifying specifics, like colors, clothing, and carried items.

Style presets only adjust how the user-facing text reads; the model's step-by-step observations and threat level scoring guidance are unaffected. Results vary by model, so it is worth comparing presets against saved debug output using `testing-scripts/genai_review_tester.py` in the Frigate repository.

<ConfigTabs>
<TabItem value="ui">

Navigate to <NavPath path="Settings > Global configuration > Review" />.

- Select **GenAI config > Response style** to the desired preset (e.g., `natural`). The option labels follow the current interface language; the value saved in the configuration remains `default`, `natural`, `concise`, or `detailed`.

</TabItem>
<TabItem value="yaml">

```yaml {4}
review:
  genai:
    enabled: true
    response_style: natural
```

</TabItem>
</ConfigTabs>

## Fast Behavior Triage

Fast behavior triage is an optional early check for dangerous behaviors or phenomena while a review is still active, such as falls, fights, climbing, crowd disturbances, fire, or fare evasion. It reuses the descriptions model and preview frames, so it does not require a separate model. When a dangerous behavior or phenomenon is reported, the result always needs human review, and it does not replace the full summary that is generated when the review ends. Normal activity, such as walking, standing, talking, queuing, or routine vehicle traffic, is not reported and does not create an alert.

The configuration lives under `review.genai.fast_triage` and is disabled by default:

| Option | Default | Description |
| --- | --- | --- |
| `enabled` | `false` | Enable early behavior triage for the camera. |
| `required_zones` | `[]` | Zones that a person must enter to trigger triage; empty means any zone. |
| `interval` | `5` | Minimum seconds between fast triage starts for the same camera, including retries for a review. |
| `max_attempts` | `5` | Maximum attempts per review, including the first attempt. Set to `1` to disable retries. |
| `model_timeout` | `10` | Seconds allowed for a single model request. |
| `notify` | `false` | Send a notification for alert reviews that need human review. |
| `prompt` | unset | Optional custom prompt template. When set, it completely replaces the built-in template. Leave unset to use the built-in template. |

```yaml
review:
  genai:
    fast_triage:
      enabled: true
      required_zones:
        - yard
      interval: 5
      max_attempts: 5
      model_timeout: 10
      notify: true
      # prompt: "Custom instructions for this camera"
```

### Custom Prompt

The `prompt` field is optional. A non-empty value replaces the built-in prompt completely; Frigate does not append the built-in behavior definitions, rules, or sequence details. The structured output schema, request timeout, disabled thinking, and request retry settings are still enforced.

The built-in template is served by a read-only backend endpoint for the settings editor and is not duplicated in the frontend. It is written in English; `$preferred_language` controls the language of the generated title, summary, and evidence.

The custom template supports these variables:

| Variable | Description |
| --- | --- |
| `$camera` | Camera name for the review. |
| `$review_start` | Formatted local time when the review started. |
| `$zones` | Comma-separated zones involved in the review, or `None`. |
| `$people_tracked` | Number of people currently tracked. |
| `$frame_times` | Chronological frame list with seconds after the review started. |
| `$preferred_language` | Sentence asking for the configured language, or an empty string. |

Unrecognized variables are left unchanged. Write a literal dollar sign as `$$`.

The configuration UI uses one editor that shows the prompt currently in effect: a saved custom prompt when one exists, otherwise the built-in template. You can edit the text directly and save it, or use the icon-only restore button to clear the custom override and show the built-in template again. Both actions only change the form; nothing is saved until you save the configuration.

The icon-only translate button converts the editor content to the current UI language with the configured chat role model. The result is shown in a preview first, and you choose whether to apply or cancel it. Translation must keep every `$variable` placeholder, the original structure, thresholds, and rules; if a placeholder is missing or the result is too long, the translation is rejected and the editor content stays unchanged. A custom prompt only affects future triage attempts; it does not rerun the current review. The fast triage dialog shows only the title, description, score, and risk level; `behaviors` is used to decide whether human review is needed but is not a separate field. Keep the dangerous-behavior scope, normal-activity exclusion, clear titles, visible evidence, and human-review wording when editing the template.

### Trigger Conditions

Fast triage starts only after a review has at least one tracked person. It then runs when either:

- `required_zones` is empty, so any person can trigger the check.
- The person overlaps one of the configured `required_zones`.
- At least two person tracks are active at the same time.

The two-person condition is intended to catch interactions such as fights without requiring a zone. It does not measure the distance between people.

Each camera has its own `interval`. It limits how often a fast triage attempt can start for that camera, including retries for the same review and starts for other active reviews. The default is 5 seconds.

### Frames and Timeouts

Fast triage reads the most recent 4 to 6 preview frames from the active review, at roughly 180p and about 1 frame per second. It does not read recordings and does not wait for higher-quality frames. This keeps the check fast and inexpensive.

Each attempt has two time limits:

- Up to 4 seconds can be spent waiting for preview frames.
- The model call uses `model_timeout`, which defaults to 10 seconds.
- Results that arrive after `model_timeout` expires are discarded.

### Periodic Retries

A long-running review can be evaluated more than once instead of only when it first appears:

- `interval` controls the minimum delay between fast triage starts for the same camera and defaults to 5 seconds.
- `max_attempts` controls the total number of attempts per review, including the first, and defaults to 5. Set it to `1` to disable retries.
- Attempts stop when a behavior needs review, when the maximum is reached, when the review ends, or when no descriptions model is available.
- Timeouts, failures, skipped attempts, and successful attempts without a behavior are retried.
- The latest result replaces the previous fast triage result for the same review.

### Results

The result is stored separately from the full review summary in `ReviewSegment.data.fast_triage`. It contains a status, a clear overall `title`, a `summary`, a `behaviors` list, an overall `score` from 0.0 to 1.0, and a `risk_level` from 0 to 2. Each behavior reports a clear `title`, a confidence from 0.5 to 1.0, and short visible evidence. The overall `score` reflects the confidence or urgency of the whole result, not the confidence of a single behavior. `risk_level` uses the shared Review levels: `0` None, `1` Suspicious, and `2` Serious. `0` is used only when `behaviors` is empty. Any of the built-in serious examples, such as climbing a fence or gate, fare evasion, fighting, falling, crowd gathering or rioting, fire, smoke, explosion, chasing, throwing objects, damaging facilities, or entering a restricted area, must use `2` when identified. `1` is reserved for an unlisted but reportable suspicious behavior or phenomenon with visible evidence.

The model merges duplicates, reports any dangerous behavior or phenomenon with visible evidence, orders findings from most to least important, usually returns 1 to 3 entries, keeps every independent finding, and never exceeds 8 entries. The built-in examples include climbing a fence or gate, passing a fare-controlled area without paying, fighting, falling, a crowd gathering or rioting, fire, smoke, explosion, chasing, throwing objects, damaging facilities, and entering a restricted area. The list is not exhaustive. Normal activity does not appear in `behaviors`.

When `behaviors` is empty, `needs_review` is false, `score` and `risk_level` are 0, and no fast triage alert, notification, or video title is created. When at least one behavior is reported, the backend sets `needs_review` to true, `risk_level` is 1 or 2, and `score` is between 0 and 1. The model does not decide whether a review is required. Titles describe the visible action or phenomenon and the people, vehicles, objects, or place involved; vague wording such as "possible", "suspected", "abnormal", or "anomaly" is not used.

The fast triage dialog shows exactly four fields: title, description, score as a percentage, and risk level. `behaviors` is used to decide whether human review is needed and is not shown as a separate dialog field. The risk level uses the shared Review labels: `0` None, `1` Suspicious, and `2` Serious; the same labels appear in the review AI analysis dialog and the review list. A successful result with a title appears at the top of the alert video. If the full review summary already has a title, that title is shown instead so the two do not overlap. Historical results that contain only the old `possible_fall`, `possible_fight`, `possible_climb`, and `possible_fare_evasion` fields, or that are missing `score` and `risk_level`, are still readable in the UI. Missing values fall back to the highest reported behavior confidence and to risk level 1 when any behavior was detected.

Statuses are:

| Status | Meaning |
| --- | --- |
| `success` | The model returned a usable result. |
| `timeout` | The model call or frame collection timed out. |
| `failed` | The request or response could not be processed. |
| `unavailable` | No GenAI provider with the `descriptions` role is available. |
| `skipped` | Not enough preview frames were available to run triage. |

### Notifications

Fast triage notifications are opt-in per camera with `notify: true`. A notification is sent only when all of these are true:

- Fast triage completes with a result that needs human review.
- The review severity is `alert`.
- The camera has fast triage notifications enabled.
- The camera notification cooldown allows another notification.

Periodic retries for the same review do not send duplicate notifications. Fast triage does not create a new alert, does not change the review severity, and does not add alert labels. It also does not suppress the normal full summary notification. When `notify` is false, fast triage results are only shown in the UI.

## Review Reports

Along with individual review item summaries, Generative AI can also produce a single report of review items from all cameras marked "suspicious" over a specified time period (for example, a daily summary of suspicious activity while you're on vacation).

### Requesting Reports Programmatically

Review reports can be requested via the [API](/integrations/api/generate-review-summary-review-summarize-start-start-ts-end-end-ts-post) by sending a POST request to `/api/review/summarize/start/{start_ts}/end/{end_ts}` with Unix timestamps.

For Home Assistant users, there is a built-in service (`frigate.review_summarize`) that makes it easy to request review reports as part of automations or scripts. This allows you to automatically generate daily summaries, vacation reports, or custom time period reports based on your specific needs.

## Troubleshooting

If summaries are not being generated, or the generated summaries are not what you expect, see [How do I debug GenAI issues?](/configuration/genai/genai_config#how-do-i-debug-genai-issues).
