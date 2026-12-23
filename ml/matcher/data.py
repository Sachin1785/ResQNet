"""Claim/image pair construction and leakage-safe splits for ResQNetMatcher.

Lifted from the notebook's cold-start cells (v3) into plain Python so results are reproducible
outside Colab. Input is a list of records:

    {"image_id": str, "image_path": str, "disaster_type": str, "claims": [str, ...]}

where `claims` are true statements about that image (e.g. DisasterVQA question/answer pairs
rewritten as claims). Output pairs:

    {"image_id", "image_path", "claim", "label": 1|0, "neg_type": "pos"|"contradiction"|"cross_image"}

* positives: the image's own (non-generic) claims
* contradiction negatives: the claim with its disaster word swapped for another disaster type
* cross-image negatives: a claim from a different image of a *different* disaster type
* generic claims ("smoke visible", "damage present", ...) are dropped: they are true of almost
  every disaster image and teach the model nothing but label noise
* splits are by image_id (70/15/15, seed 42) and asserted disjoint
"""
import csv
import hashlib
import os
import random
import re
from collections import defaultdict

GENERIC_KEYWORDS = ["damage", "smoke", "visible", "present", "debris", "emergency", "vehicles"]
GENERIC_MAX_WORDS = 4
DISASTER_WORDS = {
    "fire": ["fire", "flames", "burning", "wildfire"],
    "flood": ["flood", "flooded", "flooding", "water"],
    "earthquake": ["earthquake", "collapsed", "rubble"],
    "storm": ["storm", "hurricane", "cyclone", "tornado"],
    "accident": ["accident", "crash", "collision"],
    "landslide": ["landslide", "mudslide"],
}
SPLIT_FRACTIONS = (0.70, 0.15, 0.15)
SEED = 42


def is_generic(claim):
    """Short claims made only of generic words carry no image-specific information."""
    words = re.findall(r"[a-z]+", claim.lower())
    if not words:
        return True
    content = [w for w in words if w not in {"a", "an", "the", "is", "are", "of", "in", "there", "some", "and"}]
    return bool(len(content) <= GENERIC_MAX_WORDS and all(any(k in w for k in GENERIC_KEYWORDS) for w in content))


def contradict(claim, disaster_type, rng):
    """Swap the disaster word for one from a different type. None if the claim names no disaster."""
    others = [t for t in DISASTER_WORDS if t != disaster_type]
    for word in sorted(DISASTER_WORDS.get(disaster_type, []), key=len, reverse=True):
        pattern = re.compile(rf"\b{re.escape(word)}\b", re.IGNORECASE)
        if pattern.search(claim):
            repl = rng.choice(DISASTER_WORDS[rng.choice(others)])
            return pattern.sub(repl, claim, count=1)
    return None


def make_claim_pairs(records, seed=SEED, cross_per_image=1):
    rng = random.Random(seed)
    by_type = defaultdict(list)
    for r in records:
        by_type[r["disaster_type"]].append(r)
    pairs = []
    for r in records:
        claims = [c for c in r["claims"] if not is_generic(c)]
        for c in claims:
            pairs.append({**_base(r), "claim": c, "label": 1, "neg_type": "pos"})
            neg = contradict(c, r["disaster_type"], rng)
            if neg and neg.lower() != c.lower():
                pairs.append({**_base(r), "claim": neg, "label": 0, "neg_type": "contradiction"})
        other_types = [t for t in by_type if t != r["disaster_type"]]
        for _ in range(cross_per_image if claims and other_types else 0):
            donor = rng.choice(by_type[rng.choice(other_types)])
            donor_claims = [c for c in donor["claims"] if not is_generic(c)]
            if donor_claims:
                pairs.append({**_base(r), "claim": rng.choice(donor_claims), "label": 0, "neg_type": "cross_image"})
    return pairs


def _base(r):
    return {"image_id": r["image_id"], "image_path": r["image_path"], "disaster_type": r["disaster_type"]}


def split_image_ids(image_ids, seed=SEED, fractions=SPLIT_FRACTIONS):
    """Deterministic image-level split. Same input set -> same split regardless of order."""
    ids = sorted(set(image_ids))
    rng = random.Random(seed)
    rng.shuffle(ids)
    n = len(ids)
    a = round(n * fractions[0])
    b = a + round(n * fractions[1])
    split = {"train": ids[:a], "val": ids[a:b], "test": ids[b:]}
    assert_disjoint(split)
    return split


def assert_disjoint(split):
    seen = {}
    for name, ids in split.items():
        for i in ids:
            assert i not in seen, f"image {i} in both {seen[i]} and {name}"
            seen[i] = name


def apply_split(pairs, split):
    where = {i: name for name, ids in split.items() for i in ids}
    out = defaultdict(list)
    for p in pairs:
        out[where[p["image_id"]]].append(p)
    return dict(out)


def export_split_manifests(split, out_dir):
    """Write splits/<name>.csv with image ids + a checksum so a run can prove which split it used."""
    os.makedirs(out_dir, exist_ok=True)
    digest = hashlib.sha256()
    for name in ("train", "val", "test"):
        with open(os.path.join(out_dir, f"{name}.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["image_id"])
            for i in split[name]:
                w.writerow([i])
                digest.update(f"{name}:{i}\n".encode())
    with open(os.path.join(out_dir, "SHA256"), "w", encoding="utf-8") as f:
        f.write(digest.hexdigest() + "\n")
    return digest.hexdigest()


def load_split_manifests(out_dir):
    split = {}
    for name in ("train", "val", "test"):
        with open(os.path.join(out_dir, f"{name}.csv"), encoding="utf-8") as f:
            split[name] = [row["image_id"] for row in csv.DictReader(f)]
    assert_disjoint(split)
    return split
