"""Tests for GenAI prompt builders."""

import unittest

from myVision.activity_contexts import ACTIVITY_CONTEXTS
from myVision.config.camera.review import ReviewResponseStyleEnum
from myVision.genai.prompts import (
    FAST_TRIAGE_PROMPT_TEMPLATE,
    FAST_TRIAGE_PROMPT_VARIABLES,
    REVIEW_DESCRIPTION_FIELD_GUIDELINES,
    REVIEW_RESPONSE_STYLES,
    build_activity_prompt_polish_prompt,
    build_fast_behavior_triage_prompt,
    build_fast_behavior_triage_response_format,
    build_fast_triage_prompt_translation_prompt,
    build_object_prompt_polish_prompt,
    build_review_description_prompt,
    build_review_description_response_format,
    build_review_summary_prompt,
    fast_triage_prompt_template,
    fast_triage_prompt_variables,
    get_review_field_guidelines,
)


class TestReviewDescriptionResponseFormat(unittest.TestCase):
    def _schema(self, concerns: list[str]) -> dict:
        response_format = build_review_description_response_format(concerns)
        self.assertTrue(response_format["json_schema"]["strict"])
        return response_format["json_schema"]["schema"]

    def test_every_property_is_required_for_strict_mode(self):
        for concerns in ([], ["a person loitering near the gate"]):
            with self.subTest(concerns=concerns):
                schema = self._schema(concerns)
                self.assertEqual(set(schema["properties"]), set(schema["required"]))

    def test_time_is_never_requested(self):
        schema = self._schema(["a person loitering near the gate"])
        self.assertNotIn("time", schema["properties"])
        self.assertNotIn("time", schema["required"])

    def test_completion_time_is_never_requested(self):
        schema = self._schema(["a person loitering near the gate"])
        self.assertNotIn("generated_at", schema["properties"])
        self.assertNotIn("generated_at", schema["required"])

    def test_concerns_omitted_when_not_configured(self):
        schema = self._schema([])
        self.assertNotIn("other_concerns", schema["properties"])
        self.assertNotIn("other_concerns", schema["required"])

    def test_concerns_requested_as_plain_list_when_configured(self):
        schema = self._schema(["a person loitering near the gate"])
        concerns = schema["properties"]["other_concerns"]
        self.assertEqual(concerns["type"], "array")
        self.assertEqual(concerns["items"], {"type": "string"})
        self.assertNotIn("anyOf", concerns)
        self.assertNotIn("default", concerns)

    def test_schema_is_not_shared_between_calls(self):
        self._schema(["a person loitering near the gate"])
        self.assertNotIn("other_concerns", self._schema([])["properties"])


class TestReviewResponseStyle(unittest.TestCase):
    def _build_prompt(self, response_style: str = "default") -> str:
        review_data = {
            "camera": "Front Door",
            "start": "Monday, 09:30 AM",
            "duration": 25,
            "zones": [],
            "unified_objects": ["person"],
        }
        return build_review_description_prompt(
            review_data,
            [b"fake-image"],
            [],
            None,
            "activity context",
            response_style,
        )

    def test_default_style_leaves_prompt_unchanged(self):
        self.assertEqual(
            get_review_field_guidelines("default"),
            REVIEW_DESCRIPTION_FIELD_GUIDELINES,
        )
        self.assertEqual(self._build_prompt("default"), self._build_prompt())

    def test_unknown_style_leaves_prompt_unchanged(self):
        self.assertEqual(self._build_prompt("unknown"), self._build_prompt())

    def test_styles_replace_user_facing_field_guidance(self):
        default_prompt = self._build_prompt()
        for style, overrides in REVIEW_RESPONSE_STYLES.items():
            prompt = self._build_prompt(style)
            for field_name, guidance in overrides.items():
                self.assertIn(f"- `{field_name}`: {guidance}", prompt)
                self.assertNotIn(
                    REVIEW_DESCRIPTION_FIELD_GUIDELINES[field_name], prompt
                )
            # Everything outside the overridden guidance lines is unchanged
            self.assertEqual(
                [
                    line
                    for line in prompt.splitlines()
                    if not any(line.startswith(f"- `{f}`:") for f in overrides)
                ],
                [
                    line
                    for line in default_prompt.splitlines()
                    if not any(line.startswith(f"- `{f}`:") for f in overrides)
                ],
            )

    def test_styles_never_touch_reasoning_or_threat_fields(self):
        # observations is a reasoning scaffold and potential_threat_level is
        # scoring guidance; presets restyle only the user-facing fields.
        for overrides in REVIEW_RESPONSE_STYLES.values():
            self.assertTrue(
                set(overrides) <= {"scene", "title", "shortSummary"},
                f"unexpected override fields: {set(overrides)}",
            )

    def test_every_style_states_length_and_name_rules(self):
        # The schema caps these fields and grammar-constrained providers cut
        # text off at the cap, and models only reliably use names when each
        # field asks for them.
        for style in ["default", *REVIEW_RESPONSE_STYLES]:
            fields = get_review_field_guidelines(style)
            self.assertIn("no more than five sentences", fields["scene"])
            self.assertIn("one", fields["shortSummary"])
            self.assertIn("sentence", fields["shortSummary"])

            for field_name in ("scene", "title", "shortSummary"):
                self.assertIn("always use their name", fields[field_name])

    def test_config_enum_matches_style_presets(self):
        enum_styles = {e.value for e in ReviewResponseStyleEnum}
        self.assertEqual(enum_styles, {"default", *REVIEW_RESPONSE_STYLES})

    def test_enum_value_selects_preset(self):
        prompt = self._build_prompt(ReviewResponseStyleEnum.natural)
        self.assertIn(
            REVIEW_RESPONSE_STYLES["natural"]["shortSummary"],
            prompt,
        )


class TestActivityContextPrompt(unittest.TestCase):
    def _build_prompt(self, activity_context_prompt: str) -> str:
        review_data = {
            "camera": "Front Door",
            "start": "Monday, 09:30 AM",
            "duration": 25,
            "zones": [],
            "unified_objects": ["person"],
        }
        return build_review_description_prompt(
            review_data,
            [b"fake-image"],
            [],
            None,
            activity_context_prompt,
        )

    def test_template_prompt_is_injected_verbatim(self):
        prompt = ACTIVITY_CONTEXTS["indoor_office"].prompt
        self.assertIn(prompt.strip(), self._build_prompt(prompt))

    def test_every_template_is_injected(self):
        for name, context in ACTIVITY_CONTEXTS.items():
            with self.subTest(context=name):
                self.assertIn(
                    context.prompt.strip(), self._build_prompt(context.prompt)
                )


class TestClassificationStateChanges(unittest.TestCase):
    def _build_prompt(self, **extra) -> str:
        review_data = {
            "camera": "Front Door",
            "start": "Monday, 09:30 AM",
            "duration": 25,
            "zones": [],
            "unified_objects": ["person"],
            **extra,
        }
        return build_review_description_prompt(
            review_data, [b"fake-image"], [], None, "activity context"
        )

    def test_no_changes_leaves_prompt_unchanged(self):
        self.assertEqual(
            self._build_prompt(classification_state_changes=[]),
            self._build_prompt(),
        )
        self.assertNotIn("## State Changes", self._build_prompt())

    def test_changes_are_listed_before_objects(self):
        change = "front gate changed from closed to open, 12s into the activity"
        prompt = self._build_prompt(classification_state_changes=[change])
        self.assertIn(f"\n- {change}\n\n## Objects in Scene", prompt)
        self.assertLess(
            prompt.index("## Sequence Details"), prompt.index("## State Changes")
        )

    def test_summary_describes_state_changes_only_when_present(self):
        event = {"title": "Person at door", "camera": "Front Door", "context": []}
        without = build_review_summary_prompt(0, 3600, [event], None)
        self.assertNotIn('"state_changes"', without)

        context_event = {
            **event,
            "context": [
                {"camera": "Driveway", "state_changes": ["gate changed from a to b"]}
            ],
        }
        with_changes = build_review_summary_prompt(0, 3600, [context_event], None)
        self.assertIn('- "state_changes"', with_changes)


class TestActivityPromptPolishPrompt(unittest.TestCase):
    def test_requires_markdown_structure(self):
        prompt = build_activity_prompt_polish_prompt("Chinese (Simplified)")
        self.assertIn("Markdown", prompt)
        self.assertIn("heading per threat level", prompt)

    def test_preserves_original_rules(self):
        prompt = build_activity_prompt_polish_prompt()
        self.assertIn("Keep every rule", prompt)
        self.assertIn("threat level", prompt)

    def test_states_the_requested_language(self):
        prompt = build_activity_prompt_polish_prompt("Chinese (Simplified)")
        self.assertIn("Chinese (Simplified)", prompt)

    def test_omits_the_language_sentence_when_unknown(self):
        prompt = build_activity_prompt_polish_prompt()
        self.assertNotIn("Write the rewritten prompt in", prompt)

    def test_does_not_embed_template_names(self):
        prompt = build_activity_prompt_polish_prompt("English")
        for name in ACTIVITY_CONTEXTS:
            with self.subTest(name=name):
                self.assertNotIn(name, prompt)


class TestObjectPromptPolishPrompt(unittest.TestCase):
    def test_requires_markdown_structure(self):
        prompt = build_object_prompt_polish_prompt("Chinese (Simplified)")
        self.assertIn("Markdown", prompt)

    def test_preserves_the_original_intent_and_placeholders(self):
        prompt = build_object_prompt_polish_prompt()
        self.assertIn("Preserve the original intent", prompt)
        self.assertIn("placeholders", prompt)

    def test_states_the_requested_language(self):
        prompt = build_object_prompt_polish_prompt("Chinese (Simplified)")
        self.assertIn("Chinese (Simplified)", prompt)

    def test_omits_the_language_sentence_when_unknown(self):
        prompt = build_object_prompt_polish_prompt()
        self.assertNotIn("Write the rewritten prompt in", prompt)

    def test_does_not_reuse_activity_context_guidance(self):
        prompt = build_object_prompt_polish_prompt()
        self.assertNotIn("threat level", prompt)
        self.assertNotIn("activity context", prompt)


class TestFastTriagePromptTranslationPrompt(unittest.TestCase):
    def test_preserves_variables_and_original_content(self):
        prompt = build_fast_triage_prompt_translation_prompt()
        self.assertIn("variable placeholder", prompt)
        self.assertIn("leading `$`", prompt)
        self.assertIn("structure", prompt)
        self.assertIn("thresholds", prompt)
        self.assertIn("time windows", prompt)

    def test_states_the_requested_language(self):
        prompt = build_fast_triage_prompt_translation_prompt("Chinese (Simplified)")
        self.assertIn("Chinese (Simplified)", prompt)

    def test_omits_the_language_sentence_when_unknown(self):
        prompt = build_fast_triage_prompt_translation_prompt()
        self.assertNotIn("Write the translated prompt in", prompt)

    def test_does_not_append_builtin_rules(self):
        prompt = build_fast_triage_prompt_translation_prompt("English")
        self.assertIn("Do not append built-in behavior definitions", prompt)
        self.assertNotIn("Report dangerous behaviors or phenomena", prompt)


class TestFastBehaviorTriagePrompt(unittest.TestCase):
    def _prompt(
        self,
        preferred_language: str | None = None,
        prompt_template: str | None = None,
    ) -> str:
        return build_fast_behavior_triage_prompt(
            {
                "id": "review-id",
                "camera": "Front Door",
                "start_time": 1796367000.0,
                "data": {
                    "zones": ["yard"],
                    "person_count": 2,
                    "person_zones": ["yard"],
                },
            },
            [1796367001.0, 1796367002.5, 1796367004.0],
            preferred_language,
            prompt_template,
        )

    def test_reports_generic_dangerous_behaviors_and_phenomena(self):
        prompt = self._prompt()

        self.assertIn("Report only visible actions or phenomena", prompt)
        self.assertIn("dangerous behaviors or phenomena", prompt)
        self.assertIn("personal injury", prompt)
        self.assertIn("property loss", prompt)
        self.assertIn("operational safety risk", prompt)
        self.assertIn("access or fare rules", prompt)
        self.assertIn("climbing a fence, gate, or barrier", prompt)
        self.assertIn("fare evasion", prompt)
        self.assertIn("fighting or struggling", prompt)
        self.assertIn("falling or collapsing", prompt)
        self.assertIn("crowd gathering", prompt)
        self.assertIn("fire", prompt)
        self.assertIn("explosion", prompt)

    def test_examples_are_not_exhaustive(self):
        self.assertIn("Examples, not exhaustive:", self._prompt())

    def test_excludes_normal_activity(self):
        prompt = self._prompt()

        self.assertIn(
            "Do not report normal walking, standing, talking, queuing, playing, "
            "routine work, or normal vehicle traffic.",
            prompt,
        )
        self.assertIn("Use an empty list for normal activity.", prompt)

    def test_requires_clear_direct_titles(self):
        prompt = self._prompt()

        self.assertIn("Use direct wording", prompt)
        self.assertIn("max 80 characters", prompt)
        self.assertIn("headline shown on the review card and alert video", prompt)
        self.assertIn("most important visible action or phenomenon", prompt)
        self.assertIn("people, vehicles, objects, or place", prompt)
        self.assertIn(
            "never use possible, suspected, abnormal, anomaly, unusual, "
            "疑似, 异常, or 可疑.",
            prompt,
        )

    def test_maps_output_fields_to_review_ui(self):
        prompt = self._prompt()

        self.assertIn("headline shown on the review card and alert video", prompt)
        self.assertIn("fast-triage dialog description", prompt)
        self.assertIn("reportable dangerous behaviors or phenomena", prompt)

    def test_requests_empty_list_when_only_normal_activity_is_visible(self):
        prompt = self._prompt()

        self.assertIn("Use an empty list for normal activity.", prompt)
        self.assertIn("never exceed 8", prompt)

    def test_states_chronological_frames_and_offsets(self):
        prompt = self._prompt()

        self.assertIn("Review these chronological camera frames.", prompt)
        self.assertIn("Frame 1: 1.0 seconds after the review started", prompt)
        self.assertIn("Frame 2: 2.5 seconds after the review started", prompt)
        self.assertIn("Frame 3: 4.0 seconds after the review started", prompt)

    def test_requires_review_when_needed_and_forbids_identity_or_intent(self):
        prompt = self._prompt()

        self.assertIn("including whether review is needed", prompt)
        self.assertIn("Do not identify people or infer intent.", prompt)

    def test_confidence_range_is_explicit(self):
        self.assertIn("confidence 0.5-1.0", self._prompt())

    def test_score_is_overall_urgency(self):
        prompt = self._prompt()

        self.assertIn("`score` is overall urgency from 0 to 1", prompt)
        self.assertIn("is 0 when `behaviors` is empty", prompt)

    def test_risk_level_uses_no_risk_suspicious_and_serious_levels(self):
        prompt = self._prompt()

        self.assertIn(
            "`risk_level` is 0 for no risk only when `behaviors` is empty",
            prompt,
        )
        self.assertIn("1 for a suspicious behavior/phenomenon", prompt)
        self.assertIn("2 for a serious behavior/phenomenon", prompt)
        self.assertIn("If any example is identified, use 2", prompt)
        self.assertIn(
            "use 1 only for an unlisted reportable suspicious behavior/phenomenon",
            prompt,
        )

    def test_states_requested_language(self):
        prompt = self._prompt("Chinese (Simplified)")

        self.assertIn(
            "Write titles, evidence, and summary text in Chinese (Simplified).",
            prompt,
        )

    def test_omits_language_sentence_when_unknown(self):
        prompt = self._prompt()

        self.assertNotIn("Write titles, evidence, and summary text in", prompt)

    def test_substitutes_dynamic_values(self):
        prompt = self._prompt()

        self.assertIn("Camera: Front Door", prompt)
        self.assertIn("Zones: yard", prompt)
        self.assertIn("People tracked: 2", prompt)

    def test_custom_template_fully_replaces_the_built_in_prompt(self):
        prompt = self._prompt(
            prompt_template=(
                "Custom camera=$camera zones=$zones people=$people_tracked "
                "frames=$frame_times language=$preferred_language"
            )
        )

        self.assertTrue(prompt.startswith("Custom camera=Front Door"))
        self.assertIn("zones=yard", prompt)
        self.assertIn("people=2", prompt)
        self.assertIn("Frame 1: 1.0 seconds after the review started", prompt)
        self.assertNotIn("Review these chronological camera frames.", prompt)
        self.assertNotIn("## Rules", prompt)

    def test_custom_template_keeps_unknown_variables(self):
        prompt = self._prompt(prompt_template="Keep $unknown and use $camera.")

        self.assertEqual(prompt, "Keep $unknown and use Front Door.")

    def test_blank_custom_template_falls_back_to_the_built_in_prompt(self):
        for template in (None, "", "   \n\t "):
            with self.subTest(template=template):
                self.assertIn(
                    "Review these chronological camera frames.",
                    self._prompt(prompt_template=template),
                )

    def test_literal_dollar_sign_in_custom_template(self):
        prompt = self._prompt(prompt_template="Cost is $$5 on $camera.")

        self.assertEqual(prompt, "Cost is $5 on Front Door.")


class TestFastBehaviorTriagePromptCatalog(unittest.TestCase):
    def test_template_accessor_returns_the_built_in_template(self):
        self.assertEqual(fast_triage_prompt_template(), FAST_TRIAGE_PROMPT_TEMPLATE)

    def test_variable_accessor_lists_supported_variables(self):
        variables = fast_triage_prompt_variables()

        self.assertEqual(variables, FAST_TRIAGE_PROMPT_VARIABLES)
        self.assertEqual(
            {variable["name"] for variable in variables},
            {
                "camera",
                "review_start",
                "zones",
                "people_tracked",
                "frame_times",
                "preferred_language",
            },
        )

        for variable in variables:
            self.assertTrue(variable["description"])

    def test_template_contains_every_documented_variable(self):
        for variable in FAST_TRIAGE_PROMPT_VARIABLES:
            self.assertIn(f"${variable['name']}", FAST_TRIAGE_PROMPT_TEMPLATE)

    def test_built_in_template_is_at_most_2000_characters(self):
        self.assertLessEqual(len(FAST_TRIAGE_PROMPT_TEMPLATE), 2000)


class TestFastBehaviorTriageResponseFormat(unittest.TestCase):
    def test_uses_strict_schema_for_the_triage_output(self):
        response_format = build_fast_behavior_triage_response_format()

        self.assertEqual(response_format["type"], "json_schema")
        self.assertTrue(response_format["json_schema"]["strict"])
        self.assertEqual(response_format["json_schema"]["name"], "fast_behavior_triage")

    def test_requires_a_title_and_summary(self):
        schema = build_fast_behavior_triage_response_format()["json_schema"]["schema"]

        self.assertEqual(
            set(schema["properties"]),
            {"title", "behaviors", "summary", "score", "risk_level"},
        )
        self.assertEqual(
            set(schema["required"]),
            {"title", "summary", "score", "risk_level"},
        )
        self.assertFalse(schema["additionalProperties"])

    def test_describes_overall_score_and_risk_level(self):
        schema = build_fast_behavior_triage_response_format()["json_schema"]["schema"]
        score = schema["properties"]["score"]
        risk_level = schema["properties"]["risk_level"]

        self.assertEqual(score["minimum"], 0.0)
        self.assertEqual(score["maximum"], 1.0)
        self.assertEqual(risk_level["minimum"], 0)
        self.assertEqual(risk_level["maximum"], 2)
        self.assertIn("normal", risk_level["description"])
        self.assertIn("needs review", risk_level["description"])
        self.assertIn("security concern", risk_level["description"])

    def test_describes_generic_behavior_items(self):
        schema = build_fast_behavior_triage_response_format()["json_schema"]["schema"]
        behavior = schema["$defs"]["FastBehaviorFinding"]

        self.assertEqual(
            set(behavior["properties"]),
            {"title", "confidence", "evidence"},
        )
        self.assertEqual(
            set(behavior["required"]),
            {"title", "confidence", "evidence"},
        )
        self.assertEqual(behavior["properties"]["confidence"]["minimum"], 0.5)
        self.assertEqual(behavior["properties"]["confidence"]["maximum"], 1.0)
        self.assertEqual(schema["properties"]["behaviors"]["maxItems"], 8)


if __name__ == "__main__":
    unittest.main()
