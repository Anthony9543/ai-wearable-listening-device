"""Synthetic confirmed-speaker window acceptance checks."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import wave

import numpy as np
from speaker_labels import SpeakerLabeler, RATE
from storage import speaker_feedback_hash, stable_id


class SpeakerWindows(unittest.TestCase):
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
