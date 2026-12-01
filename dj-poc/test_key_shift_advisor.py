import unittest
from key_clash_meter import KeyReading, MeterResult, camelot_position
from key_shift_advisor import KeyShiftAdvisor, advise


def reading(key, confidence=0.8):
    return KeyReading(key=key, position=camelot_position(key), confidence=confidence)


def report(*, detected="F# major", effective="F# major", shift=0.0,
           compatible=False, low_confidence=(), messages=()):
    return MeterResult(
        sources=("vocal.mp3", "instrumental.mp3"),
        vocal=reading("D major"), instrumental_detected=reading(detected),
        instrumental=reading(effective), pitch_shift_semitones=shift,
        distance=None if compatible is None else 4, compatible=compatible,
        low_confidence=low_confidence, messages=messages,
    )


class KeyShiftAdvisorTests(unittest.TestCase):
    def test_four_minimum_shifts_use_effective_key(self):
        result = advise(report(detected="E major", effective="F# major", shift=2.0))

        actual = {(option.stem, option.semitones): (option.target_key, option.target_position)
                  for option in result.options}
        self.assertEqual(actual, {
            ("instrumental", 1): ("G major", "9B"),
            ("instrumental", -4): ("D major", "10B"),
            ("vocal", 4): ("F# major", "2B"),
            ("vocal", -1): ("C# major", "3B"),
        })
        self.assertEqual([(option.rank, option.stem, option.risk) for option in result.options], [
            (1, "instrumental", "Moderate"), (2, "vocal", "Moderate"),
            (3, "instrumental", "High"), (4, "vocal", "High"),
        ])
        self.assertTrue(result.no_low_risk_option)
        self.assertIn("No low-risk option exists.", result.messages)

    def test_same_effective_key_can_have_different_processing_risk(self):
        result = advise(report())

        self.assertEqual((result.options[0].stem, result.options[0].semitones, result.options[0].risk),
                         ("instrumental", 1, "Low"))
        self.assertFalse(result.no_low_risk_option)

    def test_compatible_and_unknown_states_keep_confidence_messages(self):
        compatible = advise(report(detected="G major", effective="G major", compatible=True))
        self.assertTrue(compatible.already_compatible)
        self.assertEqual(compatible.options, ())
        self.assertIn("Already compatible.", compatible.messages)

        unknown = advise(report(detected=None, effective=None, compatible=None,
                                low_confidence=("instrumental",), messages=("Low key confidence.",)))
        self.assertEqual(unknown.options, ())
        self.assertFalse(unknown.already_compatible)
        self.assertFalse(unknown.no_low_risk_option)
        self.assertEqual(unknown.meter.low_confidence, ("instrumental",))
        self.assertEqual(unknown.messages, ("Low key confidence.",))

    def test_rerun_publishes_an_immutable_result_and_honors_unsubscribe(self):
        advisor = KeyShiftAdvisor()
        self.assertIsNone(advisor.read_overlay_snapshot())
        observations = []

        def observe(result):
            observations.append(result)
            self.assertIs(result, advisor.read_overlay_snapshot())

        unsubscribe = advisor.subscribe(observe)
        meter = report()
        first = advisor.rerun(meter)
        second = advisor.rerun(meter)
        self.assertEqual(observations, [first, second])
        for obj, attribute, value in ((second, "messages", ()),
                                      (second.options[0], "risk", "High"),
                                      (second.meter.vocal, "key", "C major")):
            with self.assertRaises(AttributeError):
                object.__setattr__(obj, attribute, value)

        unsubscribe()
        unsubscribe()
        advisor.rerun(meter)
        self.assertEqual(observations, [first, second])

    def test_a_failing_subscriber_does_not_block_publication(self):
        advisor = KeyShiftAdvisor()
        good_observations = []

        def fail(result):
            raise RuntimeError("Overlay callback failed")

        advisor.subscribe(fail)
        advisor.subscribe(good_observations.append)
        with self.assertLogs("key_shift_advisor", level="ERROR"):
            published = advisor.rerun(report())

        self.assertIs(advisor.read_overlay_snapshot(), published)
        self.assertEqual(good_observations, [published])


if __name__ == "__main__":
    unittest.main()
