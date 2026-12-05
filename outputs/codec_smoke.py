"""Round-trip test for the host-compiled firmware encoder on an offline, synthetic PCM fixture."""
import argparse
from pathlib import Path
import wave
import numpy as np
from ima_adpcm import BLOCK, decode


def check(pcm, wire):
    decoded = decode(wire, len(pcm) // 2)
    assert len(decoded) == len(pcm)
    assert decoded == decode(wire, len(pcm) // 2, use_native=False)
    try:
        decode(wire[:-1], len(pcm) // 2)
    except ValueError:
        pass
    else:
        raise AssertionError("Truncated last block was accepted")
    position = intact_end = 0
    while position + BLOCK.size <= len(wire) - 1:
        _, _, _, count = BLOCK.unpack_from(wire, position)
        position += BLOCK.size + count // 2
        if position > len(wire) - 1:
            break
        intact_end = position
    intact = decode(wire[:intact_end], len(pcm) // 2)
    assert 0 < len(intact) < len(pcm)
    assert intact == decoded[:len(intact)]
    samples = np.frombuffer(pcm, "<i2").astype(np.float64)
    output = np.frombuffer(decoded, "<i2").astype(np.float64)
    snr = 10 * np.log10(np.sum(samples ** 2) / np.sum((samples - output) ** 2))
    assert snr >= 18, snr
    print(f"PASS ADPCM reference == native decoder and intact-prefix recovery, {snr:.2f} dB SNR, {len(pcm)/len(wire):.3f}:1 compression")
    return decoded


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("pcm", type=Path)
    parser.add_argument("adpcm", type=Path)
    parser.add_argument("--wav", type=Path)
    args = parser.parse_args()
    result = check(args.pcm.read_bytes(), args.adpcm.read_bytes())
    if args.wav:
        with wave.open(str(args.wav), "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            output.writeframes(result)
