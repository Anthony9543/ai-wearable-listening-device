"""Synthetic offline VAD and aggregation checks."""
import unittest
from unittest.mock import patch
import numpy as np
from speech_filter import detect, analyze, padded


class SpeechFilterTest(unittest.TestCase):
    def test_click_train_and_silence(self):
        clicks = np.zeros(16000 * 4, dtype=np.float32)
        clicks[::1800] = 0.9
        self.assertEqual(detect(clicks)[0], "no_speech")
        self.assertEqual(detect(np.zeros(16000, dtype=np.float32))[0], "no_speech")

    def test_span_guard_and_padding(self):
        sound = np.zeros(16000, dtype=np.float32)
        self.assertEqual(detect(sound, detector=lambda *_: [{"start": 0, "end": 3000}])[0], "no_speech")
        self.assertEqual(detect(sound, detector=lambda *_: [{"start": 4000, "end": 12000}]),
                         ("speech", [[250, 750]], 500))
        self.assertEqual(padded([[250, 750], [900, 1000]], 16000, 250), [[0, 16000]])

    def test_quiet_skips_asr_and_detector_failure_opens(self):
        class ModelMustNotRun:
            def transcribe(self, *args, **kwargs):
                raise AssertionError("No-speech chunks must skip transcription")

        self.assertEqual(analyze(ModelMustNotRun(), bytes(32000), 50)[5], "no_speech")

        def broken(*_):
            raise RuntimeError("synthetic failure")

        result = detect(np.zeros(16000, dtype=np.float32), detector=broken)
        self.assertEqual(result, ("error", [], None))

    def test_fail_open(self):
        class Model:
            def transcribe(self, audio, **options):
                assert len(audio) == 16000 and options["vad_filter"] is False
                return [], type("Info", (), {"language": "en"})()

        with patch("speech_filter.detect", return_value=("error", [], None)):
            result = analyze(Model(), bytes(32000), 50)
        self.assertEqual(result[5], "error")


if __name__ == "__main__":
    unittest.main()
