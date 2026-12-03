"""Local keyword rules for the review inbox."""
import json
from pathlib import Path
import re

from storage import stable_id


def load_rules(path=None):
    if path is None:
        path = Path(__file__).with_name("moment-rules.json")
        if not path.exists():
            path = path.with_name("moment-rules.example.json")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, list):
        raise ValueError("Moment rules must be a JSON array")
    rules = {}
    for rule in data:
        rule_id, keywords = rule["id"], rule["keywords"]
        if (not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", rule_id) or rule_id in rules or
                not isinstance(keywords, list) or not keywords or
                any(not isinstance(k, str) or not k.strip() for k in keywords)):
            raise ValueError("Moment rules require unique IDs and nonempty keywords")
        alternatives = [r"\s+".join(map(re.escape, k.split())) for k in keywords]
        rules[rule_id] = re.compile(r"(?<!\w)(?:" + "|".join(alternatives) + r")(?!\w)", re.I)
    return rules


def select_moments(passages, rules):
    results = []
    for passage in passages:
        matched = [rule_id for rule_id, pattern in rules.items() if pattern.search(passage["text"])]
        if matched:
            normalized = " ".join(passage["text"].casefold().split())
            anchor = round(passage["start_s"], 1)
            results.append({"id": stable_id("moment-v1", anchor, normalized), "rules": matched,
                            **{key: passage[key] for key in ("start_s", "end_s", "text")},
                            "speaker": passage.get("speaker"), "speaker_score": passage.get("speaker_score")})
    return results
