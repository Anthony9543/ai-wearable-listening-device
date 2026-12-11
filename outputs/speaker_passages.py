"""Match saved feedback across automatic speaker resegmentation."""

ANCHOR_TOLERANCE = 0.5


def passage_matches(span, passage):
    return (span["text"].strip().casefold() == passage["text"].strip().casefold() and
            abs(span["start_s"] - passage["start_s"]) <= ANCHOR_TOLERANCE and
            abs(span["end_s"] - passage["end_s"]) <= ANCHOR_TOLERANCE)


def word_ranges(units, mark):
    text = mark["text"].strip().casefold()
    for first, (_, word) in enumerate(units):
        if word is None or abs(word["start_s"] - mark["start_s"]) > ANCHOR_TOLERANCE:
            continue
        wording = ""
        for i in range(first, len(units)):
            token = units[i][1]
            if token is None:
                break
            wording += token["text"]
            candidate = wording.strip().casefold()
            if not text.startswith(candidate):
                break
            if candidate == text and abs(token["end_s"] - mark["end_s"]) <= ANCHOR_TOLERANCE:
                yield first, i + 1


def restore_passages(spans, marks):
    """Recover uniquely anchored word ranges without altering the artifact."""
    if not marks:
        return spans
    units = [(index, word) for index, span in enumerate(spans)
             for word in (span.get("words") or [None])]
    ranges = {}
    occupied = set()
    for mark in marks:
        exact = {index for index, span in enumerate(spans) if passage_matches(span, mark)}
        if exact:
            occupied.update(i for i, (index, _) in enumerate(units) if index in exact)
            continue
        matches = list(word_ranges(units, mark))
        if len(matches) == 1:
            ranges[matches[0]] = mark

    anchored = {}
    for (first, end), mark in sorted(ranges.items()):
        if occupied.isdisjoint(range(first, end)):
            anchored[first] = (end, mark)
            occupied.update(range(first, end))
    if not anchored:
        return spans

    display = []
    i = 0
    while i < len(units):
        index, word = units[i]
        original = spans[index]
        if i in anchored:
            end, mark = anchored[i]
        else:
            end, mark = i + 1, None
            while end < len(units) and units[end][0] == index and end not in anchored:
                end += 1
        words = [word for _, word in units[i:end]]
        if mark is None and (word is None or len(words) == len(original["words"])):
            display.append(original)
        else:
            display.append({**original, "start_s": words[0]["start_s"], "end_s": words[-1]["end_s"],
                            "text": mark["text"] if mark else "".join(w["text"] for w in words).strip(),
                            "words": words})
        i = end
    return display
