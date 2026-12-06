"""Wearable IMA ADPCM decoder. Each block carries a fresh predictor and sample count."""
import struct
import sys
import warnings

try:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import audioop
except ImportError:
    audioop = None

STEPS = (
    7,8,9,10,11,12,13,14,16,17,19,21,23,25,28,31,34,37,41,45,50,55,60,66,73,80,88,97,
    107,118,130,143,157,173,190,209,230,253,279,307,337,371,408,449,494,544,598,658,724,796,
    876,963,1060,1166,1282,1411,1552,1707,1878,2066,2272,2499,2749,3024,3327,3660,4026,
    4428,4871,5358,5894,6484,7132,7845,8630,9493,10442,11487,12635,13899,15289,16818,
    18500,20350,22385,24623,27086,29794,32767,
)
ADJUST = (-1, -1, -1, -1, 2, 4, 6, 8)
BLOCK = struct.Struct("<hBBH")


def reference(payload, predictor, index, count):
    output = bytearray()
    for pos in range(count):
        byte = payload[pos // 2]
        code = byte >> 4 if pos % 2 == 0 else byte & 15
        step = STEPS[index]
        delta = (step >> 3) + (step if code & 4 else 0)
        delta += (step >> 1) if code & 2 else 0
        delta += (step >> 2) if code & 1 else 0
        predictor = min(32767, max(-32768, predictor + (-delta if code & 8 else delta)))
        index = min(88, max(0, index + ADJUST[code & 7]))
        output.extend(struct.pack("<h", predictor))
    return output


def decode(data, max_samples, *, use_native=True):
    offset = total = 0
    output = bytearray()
    while offset < len(data):
        if len(data) - offset < BLOCK.size:
            raise ValueError("Truncated ADPCM block header")
        predictor, index, reserved, count = BLOCK.unpack_from(data, offset)
        size = count // 2
        offset += BLOCK.size
        total += count
        if not (1 <= count <= 320 and index <= 88 and reserved == 0 and
                offset + size <= len(data) and total <= max_samples):
            raise ValueError("Invalid ADPCM block")
        output.extend(struct.pack("<h", predictor))
        payload = data[offset:offset + size]
        if count % 2 == 0 and payload[-1] & 15:
            raise ValueError("Nonzero ADPCM padding nibble")
        if use_native and audioop is not None and sys.byteorder == "little":
            decoded, _ = audioop.adpcm2lin(payload, 2, (predictor, index))
            output.extend(decoded[:(count - 1) * 2])
        else:
            output.extend(reference(payload, predictor, index, count - 1))
        offset += size
    return bytes(output)
