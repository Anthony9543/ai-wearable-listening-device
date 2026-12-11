"""Synthetic confirmed-speaker window acceptance checks."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import wave

import numpy as np
from speaker_labels import SpeakerLabeler, Turn, RATE, unit
from storage import speaker_feedback_hash, stable_id


class SpeakerWindows(unittest.TestCase):
    def labeler(self, embedding):
        labeler = SpeakerLabeler.__new__(SpeakerLabeler)
        labeler.reference = unit([1, 0, 0])
        labeler.threshold = .55
        labeler.embedder = SimpleNamespace(embedding=embedding)
        return labeler

    def test_mixed_long_turn_verifies_owner_even_when_whole_turn_fails(self):
        labeler = self.labeler(lambda audio: unit([np.mean(audio), 1 - np.mean(audio), 0]))
        audio = np.repeat([1., 1., 0., 0., 0., 0.], RATE)
        raw = Turn(0, 6, 1)
        self.assertLess(labeler.score_turn(audio, raw, [raw]), labeler.threshold)
        turns = labeler.label_turns(audio, [raw])
        self.assertEqual([t.speaker for t in turns], ["Anthony", "Other 1", "Other 1"])

    def test_merge_matching_other_clusters_but_keep_second_voice_separate(self):
        vectors = {0: unit([0, 1, 0]), 1: unit([.04, .95, .12]), 2: unit([0, .55, .84])}
        labeler = self.labeler(lambda audio: vectors[int(np.mean(audio))])
        audio = np.repeat([0, 1, 2, 1], RATE*4)
        turns = labeler.label_turns(audio, [Turn(0, 4, 0), Turn(4, 8, 1), Turn(8, 12, 2), Turn(12, 16, 3)])
        self.assertEqual([turn.speaker for turn in turns],
                         ["Other 1"]*4 + ["Other 2"]*2 + ["Other 1"]*2)
        self.assertEqual({turn.cluster for turn in turns if turn.speaker == "Other 1"}, {0})

    def test_do_not_merge_simultaneous_clusters(self):
        labeler = self.labeler(lambda _: unit([0,1,0]))
        audio = np.zeros(10 * RATE)
        turns = labeler.label_turns(audio, [Turn(0, 6, 0), Turn(5, 10, 1)])
        self.assertEqual({t.speaker for t in turns if t.speaker != "Unknown"}, {"Other 1", "Other 2"})

    def test_single_cluster_and_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "processed"
            folder.mkdir()
            record = folder / "r1.json"
            signal = np.zeros(RATE * 10,dtype="<i2")
            signal[RATE:RATE*7] = 1000
            with wave.open(str(folder / "audio.wav"),"wb") as stream:
                stream.setparams((1,2,RATE,0,"NONE","not compressed"))
                stream.writeframes(signal.tobytes())
            passage = {"start_s":1.0,"end_s":7.0,"text":"Synthetic confirmed speaker"}
            frames = []
            def embed(audio):
                assert np.all(audio > 0)
                frames.append(len(audio))
                return np.array([1.,0.],dtype=np.float32)
            labeler = SpeakerLabeler.__new__(SpeakerLabeler)
            labeler.reference = np.array([1.,0.],dtype=np.float32)
            labeler.threshold = .55
            labeler.embedder = SimpleNamespace(embedding=embed)
            result = {"utterances":[passage],"wav_file":"audio.wav",
                      "speaker_turns":[{"start_s":1,"end_s":7,"cluster":0}]}
            record.write_text(json.dumps(result))
            self.assertEqual(labeler.feedback_embeddings(root,"processed/r1.json",[]),[])
            self.assertEqual(len(labeler.feedback_embeddings(root,"processed/r1.json",[passage])),3)
            self.assertEqual(frames,[RATE*2]*3)
            later={"start_s":7.0,"end_s":8.5,"text":"Later"}
            result["utterances"].append(later)
            result["speaker_turns"].append({"start_s":7,"end_s":8.5,"cluster":0})
            record.write_text(json.dumps(result))
            self.assertEqual(len(labeler.feedback_embeddings(root,"processed/r1.json",[passage,later])),3)
            result["speaker_turns"]=[]
            record.write_text(json.dumps(result))
            self.assertEqual(labeler.feedback_embeddings(root,"processed/r1.json",[passage]),[])
            short={**passage,"end_s":1.9}
            record.write_text(json.dumps({**result,"utterances":[short],
                 "speaker_turns":[{"start_s":1,"end_s":2,"cluster":0}]}))
            self.assertEqual(labeler.feedback_embeddings(root,"processed/r1.json",[short]),[])
            result["speaker_turns"]=[{"start_s":1,"end_s":7,"cluster":0}]
            rows=[("r1","artifact",json.dumps({"anthony_passages":[passage]}))]
            old=stable_id(("r1","artifact",[(1.0,7.0,passage["text"])]))
            self.assertNotEqual(speaker_feedback_hash(rows),old)
            result["speaker_turns"].append({"start_s":4,"end_s":6,"cluster":1})
            record.write_text(json.dumps(result))
            self.assertEqual(labeler.feedback_embeddings(root,"processed/r1.json",[passage]),[])
            result["speaker_turns"] = [{"start_s":1,"end_s":7,"cluster":0}]
            record.write_text(json.dumps(result))
            self.assertEqual(labeler.feedback_embeddings(root,"processed/r1.json",[{**passage,"text":"different"}]),[])


if __name__ == "__main__":
    unittest.main()
