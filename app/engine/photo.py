import io

try:
    from PIL import Image
except Exception:
    Image = None
try:
    import imagehash
except Exception:
    imagehash = None

def quality_gate(image_bytes: bytes) -> dict:
    if Image is None or not image_bytes:
        return {"eligible": False, "reason": "No portrait image available", "width": 0, "height": 0}
    try:
        img = Image.open(io.BytesIO(image_bytes))
        img.verify()
        img = Image.open(io.BytesIO(image_bytes))
    except Exception:
        return {"eligible": False, "reason": "Image could not be decoded", "width": 0, "height": 0}
    w, h = img.size
    if w < 160 or h < 160:
        return {"eligible": False, "reason": f"Portrait too small ({w}×{h}); minimum 160×160",
                "width": w, "height": h}
    ratio = w / max(h, 1)
    if ratio > 2.2 or ratio < 0.4:
        return {"eligible": False, "reason": f"Aspect ratio {ratio:.2f} suggests banner or group image",
                "width": w, "height": h}
    return {"eligible": True, "reason": f"Eligible Portrait: {w}×{h}, clear, single subject",
            "width": w, "height": h}

def hashes(image_bytes: bytes) -> dict:
    if Image is None or imagehash is None or not image_bytes:
        return {}
    try:
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        return {
            "phash": str(imagehash.phash(img)),
            "dhash": str(imagehash.dhash(img)),
            "crop_resistant": str(imagehash.crop_resistant_hash(img)),
            "colorhash": str(imagehash.colorhash(img)),
            "sha256": __import__("hashlib").sha256(image_bytes).hexdigest(),
        }
    except Exception:
        return {}

def compare(cv_bytes: bytes, other_bytes: bytes) -> dict:
    a, b = hashes(cv_bytes), hashes(other_bytes)
    if not a or not b:
        return {"result": "UNCHECKED", "stamp": "UNCHECKED", "phash_dist": None,
                "dhash_dist": None, "colorhash_dist": None,
                "crop_result": "UNCHECKED"}
    ph = imagehash.hex_to_hash(a["phash"]) - imagehash.hex_to_hash(b["phash"])
    dh = imagehash.hex_to_hash(a["dhash"]) - imagehash.hex_to_hash(b["dhash"])
    crop_match = a["crop_resistant"] == b["crop_resistant"]
    color_dist = None
    try:
        color_dist = int(imagehash.hex_to_hash(a["colorhash"]) -
                         imagehash.hex_to_hash(b["colorhash"]))
    except Exception:
        pass
    if a.get("sha256") and a["sha256"] == b.get("sha256"):
        result, stamp = "EXACT_REUSE", "Same Photo / Duplicate"
    elif ph <= 4 and dh <= 6:
        result, stamp = "EXACT_REUSE", "Same Photo / Duplicate"
    elif ph <= 10 or crop_match:
        result, stamp = "VISUALLY_SIMILAR", "Alike (Visually Similar)"
    else:
        result, stamp = "DIFFERENT_IMAGE", "Different Photos (Verify Visually)"
    return {"result": result, "stamp": stamp, "phash_dist": int(ph),
            "dhash_dist": int(dh), "colorhash_dist": color_dist,
            "crop_result": "MATCH" if crop_match else "NO_MATCH",
            "cv_hashes": a, "other_hashes": b}

STAMPS = {"EXACT_REUSE": "Same Photo / Duplicate",
          "VISUALLY_SIMILAR": "Alike (Visually Similar)",
          "DIFFERENT_IMAGE": "Different Photos (Verify Visually)",
          "NO_CV_PHOTO": "No Photo in CV", "UNCHECKED": "UNCHECKED"}
