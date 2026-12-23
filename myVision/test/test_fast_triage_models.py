"""Tests for fast behavior triage output models."""

import unittest

from pydantic import ValidationError

from myVision.genai.types import FastBehaviorFinding, FastTriageOutput


def _finding(
    title: str = "Person climbing the yard fence",
    confidence: float = 0.8,
) -> dict:
    return {
        "title": title,
        "confidence": confidence,
        "evidence": "A person is halfway over the fence.",
    }


def _output(**overrides) -> dict:
    data = {
        "title": "Person climbing the yard fence",
        "behaviors": [_finding()],
        "summary": "A person should review the footage.",
        "score": 0.8,
        "risk_level": 1,
    }
    data.update(overrides)
    return data


class TestFastBehaviorFinding(unittest.TestCase):
    def test_confidence_must_be_at_least_half(self):
        with self.assertRaises(ValidationError):
            FastBehaviorFinding(**_finding(confidence=0.49))

    def test_confidence_must_be_at_most_one(self):
        with self.assertRaises(ValidationError):
            FastBehaviorFinding(**_finding(confidence=1.01))

    def test_confidence_bounds_are_allowed(self):
        for confidence in (0.5, 1.0):
            with self.subTest(confidence=confidence):
                finding = FastBehaviorFinding(**_finding(confidence=confidence))

                self.assertEqual(finding.confidence, confidence)

    def test_title_must_not_be_empty(self):
        with self.assertRaises(ValidationError):
            FastBehaviorFinding(**_finding(title=""))

    def test_title_must_not_exceed_eighty_characters(self):
        with self.assertRaises(ValidationError):
            FastBehaviorFinding(**_finding(title="a" * 81))

        finding = FastBehaviorFinding(**_finding(title="a" * 80))

        self.assertEqual(len(finding.title), 80)

    def test_evidence_must_not_be_empty(self):
        with self.assertRaises(ValidationError):
            FastBehaviorFinding(
                title="Person climbing the fence",
                confidence=0.8,
                evidence="",
            )

    def test_evidence_must_not_exceed_one_hundred_sixty_characters(self):
        with self.assertRaises(ValidationError):
            FastBehaviorFinding(
                title="Person climbing the fence",
                confidence=0.8,
                evidence="a" * 161,
            )

    def test_extra_fields_are_rejected(self):
        with self.assertRaises(ValidationError):
            FastBehaviorFinding(**_finding(), detected=True)


class TestFastTriageOutput(unittest.TestCase):
    def test_title_is_required_and_not_empty(self):
        data = _output()
        del data["title"]

        with self.assertRaises(ValidationError):
            FastTriageOutput(**data)

        with self.assertRaises(ValidationError):
            FastTriageOutput(**_output(title=""))

    def test_title_must_not_exceed_eighty_characters(self):
        with self.assertRaises(ValidationError):
            FastTriageOutput(**_output(title="a" * 81))

    def test_summary_must_not_be_empty(self):
        with self.assertRaises(ValidationError):
            FastTriageOutput(**_output(summary=""))

    def test_summary_must_not_exceed_two_hundred_characters(self):
        with self.assertRaises(ValidationError):
            FastTriageOutput(**_output(summary="a" * 201))

    def test_behaviors_default_to_an_empty_list(self):
        output = FastTriageOutput(
            title="No dangerous behavior observed",
            summary="No dangerous behavior or phenomenon was observed.",
            score=0,
            risk_level=0,
        )

        self.assertEqual(output.behaviors, [])

    def test_empty_behaviors_are_allowed(self):
        output = FastTriageOutput(
            **_output(
                title="No dangerous behavior observed",
                behaviors=[],
                summary="No dangerous behavior or phenomenon was observed.",
                score=0,
                risk_level=0,
            )
        )

        self.assertEqual(output.behaviors, [])

    def test_score_is_required(self):
        data = _output()
        del data["score"]

        with self.assertRaises(ValidationError):
            FastTriageOutput(**data)

    def test_risk_level_is_required(self):
        data = _output()
        del data["risk_level"]

        with self.assertRaises(ValidationError):
            FastTriageOutput(**data)

    def test_score_must_be_between_zero_and_one(self):
        for score in (-0.01, 1.01):
            with self.subTest(score=score), self.assertRaises(ValidationError):
                FastTriageOutput(**_output(score=score))

    def test_score_bounds_are_allowed(self):
        output = FastTriageOutput(**_output(score=1.0))

        self.assertEqual(output.score, 1.0)

        empty = FastTriageOutput(
            **_output(
                title="No dangerous behavior observed",
                behaviors=[],
                summary="No dangerous behavior or phenomenon was observed.",
                score=0.0,
                risk_level=0,
            )
        )

        self.assertEqual(empty.score, 0.0)

    def test_risk_level_must_be_between_zero_and_two(self):
        for risk_level in (-1, 3):
            with (
                self.subTest(risk_level=risk_level),
                self.assertRaises(ValidationError),
            ):
                FastTriageOutput(**_output(risk_level=risk_level))

    def test_empty_behaviors_require_zero_score_and_risk_level(self):
        for score, risk_level in ((0.2, 0), (0, 1), (0.2, 1)):
            with (
                self.subTest(score=score, risk_level=risk_level),
                self.assertRaises(ValidationError),
            ):
                FastTriageOutput(
                    **_output(
                        title="No dangerous behavior observed",
                        behaviors=[],
                        summary="No dangerous behavior or phenomenon was observed.",
                        score=score,
                        risk_level=risk_level,
                    )
                )

    def test_behaviors_require_suspicious_or_serious_risk_level(self):
        # Reported behaviors cannot use no risk; 1 is suspicious, 2 is serious.
        with self.assertRaises(ValidationError):
            FastTriageOutput(**_output(risk_level=0))

        for risk_level in (1, 2):
            with self.subTest(risk_level=risk_level):
                output = FastTriageOutput(**_output(risk_level=risk_level))

                self.assertEqual(output.risk_level, risk_level)

    def test_risk_level_zero_is_allowed_without_behaviors(self):
        output = FastTriageOutput(
            **_output(
                title="No dangerous behavior observed",
                behaviors=[],
                summary="No dangerous behavior or phenomenon was observed.",
                score=0,
                risk_level=0,
            )
        )

        self.assertEqual(output.risk_level, 0)

    def test_multiple_generic_behaviors_are_allowed(self):
        output = FastTriageOutput(
            **_output(
                behaviors=[
                    _finding("Person climbing the yard fence", 0.82),
                    _finding("Two people fighting near the gate", 0.74),
                ],
                title="Person climbing the fence while two people fight",
            )
        )

        self.assertEqual(len(output.behaviors), 2)
        self.assertEqual(output.behaviors[0].title, "Person climbing the yard fence")
        self.assertEqual(output.behaviors[1].confidence, 0.74)

    def test_at_most_eight_behaviors_are_allowed(self):
        output = FastTriageOutput(
            **_output(behaviors=[_finding(f"Behavior {index}") for index in range(8)])
        )

        self.assertEqual(len(output.behaviors), 8)

        with self.assertRaises(ValidationError):
            FastTriageOutput(
                **_output(
                    behaviors=[_finding(f"Behavior {index}") for index in range(9)]
                )
            )

    def test_extra_fields_are_rejected(self):
        with self.assertRaises(ValidationError):
            FastTriageOutput(**_output(confirmed=False))

    def test_valid_output_parses(self):
        output = FastTriageOutput(
            **_output(
                title="Two people fighting near the gate",
                behaviors=[_finding("Two people fighting near the gate", 0.72)],
                summary="A person should review the footage.",
            )
        )

        self.assertEqual(output.title, "Two people fighting near the gate")
        self.assertEqual(output.behaviors[0].confidence, 0.72)
        self.assertEqual(output.summary, "A person should review the footage.")


if __name__ == "__main__":
    unittest.main()
