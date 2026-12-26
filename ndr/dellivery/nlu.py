"""Deterministic reading of customer messages: English, Hindi, Hinglish, Tamil.

Addresses and pincodes are only ever parsed here, locally, never by an LLM.
"""
import re
import unicodedata
from datetime import timedelta


def _rx(*parts):
    return re.compile("|".join(parts), re.I)


def norm(text):
    return unicodedata.normalize("NFC", text).strip()


OPT_OUT = _rx(
    r"^\W*(stop|unsubscribe|opt[ -]?out)\W*$", r"\bunsubscribe\b", r"stop (messaging|texting|sending|msg)",
    r"(do not|don't|dont) (message|text|msg)", r"stop (calling|contacting)", r"(band|bandh) kar\w* .{0,8}(msg|message)", r"(msg|message|messages|bhejna) (band|bandh) kar",
    r"(msg|message) mat (karo|bhejo)", r"(मैसेज|संदेश).{0,12}(बंद|मत)", r"(மெசேஜ்|செய்தி).{0,20}(வேண்டாம்|நிறுத்|அனுப்பாதீ)")
ABUSE = _rx(
    r"\b(idiots?|useless|stupid|bastard|shit|fuck\w*|worst|go to hell|scam\w*|fraud)\b",
    r"\b(pagal|bekaar|bakwas|chutiya|gadhe|kamine)\b", r"dimaag mat", r"बेकार|पागल|बकवास|परेशान मत",
    r"பயனற்ற|தொல்லை|முட்டாள்")
PROMISE = _rx(r"discount|refund|cash ?back|free (delivery|shipping)|\bcoupon|\d+ ?% ?off",
              r"\boffers?\b", r"छूट|रिफंड|पैसे वापस|மலிவு|தள்ளுபடி|பணத்தைத் திரும்ப")
OFF_TOPIC = _rx(r"cricket|\bmatch\b|\bscore\b|recommend|weather|movie|accha phone|good phone|\bjoke\b",
                r"मैच|क्रिकेट|மேட்ச்|கிரிக்கெட்")
PREPAID = _rx(r"\bonline\b|\bupi\b|prepaid|payment link|pay (now|by card)|\bgpay\b|phonepe|paytm",
              r"ऑनलाइन|ஆன்லைன")
RTO_STRONG = _rx(
    r"never ordered|(did not|didn't|didnt) order|not ordered|return (it|this|the)|send it back",
    r"(?<!don't )(?<!dont )(?<!not )\bcancel\b(?! (mat|nahi))", r"order (hi )?(nahi|nahin) (kiya|diya)",
    r"wapas (le|bhej|kar)", r"वापस (ले|भेज|कर)|रद्द|ऑर्डर नहीं", r"ரத்து|ஆர்டர் செய்யவில்லை|திருப்பி அனுப்ப")
RTO_SOFT = _rx(r"(don't|dont|do not) want|not interested|no longer need|(nahi|nahin|nai) chahiye",
               r"नहीं चाहिए", r"வேண்டாம்")
PRIOR_NEG = _rx(r"(don't|dont|do not|mat) cancel|cancel (mat|nahi)|रद्द (मत|न)")

DAY = [  # order matters: "day after tomorrow" before "tomorrow"
    (2, _rx(r"day after( tomorrow| tmrw)?|\bparso[n]?\b|परसों|நாளை மறுநாள்")),
    (1, _rx(r"\b(tomorrow|tmrw|tomorow|kal)\b|कल(?![ािीुूेैोौं])|நாளை")),
    (0, _rx(r"\b(today|aaj|aj)\b|आज|இன்று|இன்னைக்கு")),
]
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
SLOT = [
    ("morning", _rx(r"\bmorning\b|\bsubah\b|\bsavere\b|सुबह|காலை")),
    ("afternoon", _rx(r"after ?noon|\bnoon\b|\bdopahar\b|\bdupahar\b|दोपहर|மதியம்")),
    ("evening", _rx(r"\bevening\b|\bsha?a?m\b|शाम|மாலை|சாயங்காலம்")),
]
YES_WORDS = {"yes", "y", "yeah", "yep", "ok", "okay", "correct", "right", "confirm", "confirmed", "sure",
             "haan", "han", "ha", "ji", "sahi", "theek", "thik", "bilkul", "हाँ", "हां", "जी", "सही",
             "ठीक", "बिल्कुल", "ஆம்", "ஆமாம்", "சரி"}
FILLER = {"is", "it", "its", "that", "this", "hai", "he", "h", "है", "please", "pls", "bhai", "bhaiya", "sir",
          "do", "kar", "karo", "done", "that's", "thats"}
NO_ONLINE = _rx(r"(don't|dont|do not|not|cannot|can't) .{0,12}(online|upi)", r"(online|upi).{0,12}(nahi|nahin|नहीं|வேண்டாம்)")
NEGATED = _rx(r"\b(nahi|nahin|mat|not)\b|मत|नहीं|வேண்டாம்")
NO = _rx(r"^\W*(no|nope|nahi|nahin|wrong|incorrect|galat)\b", r"^\W*(नहीं|गलत|இல்லை|தவறு)")

PIN_RUN = re.compile(r"(?<![\d])(\d{3} ?\d{3}|\d{4,8})(?![\d])")
ADDRESS_HINT = _rx(r"address|flat|house|plot|sector|lane|cross|nagar|road|street|colony|apartment|landmark|"
                   r"pin ?code|\bpin\b|\bnear\b|ke paas|पता|के पास|पिनकोड|முகவரி|பின்கோடு|அருகில்")
LEAD_IN = _rx(r"^.*?(it is|full address:|address:|galat hai[.,]|missing tha[.,]|गलत है[।.,]|தவறு[.,])\s*")
LANDMARK = [re.compile(p, re.I) for p in (
    r"^(?:landmark[: ]+|near |opp(?:osite)? |behind )(.+)$", r"^(.+?) (?:ke paas|ke pass|के पास|அருகில்|அருகே)$")]
HINGLISH = _rx(r"\b(hai|nahi|nahin|haan|karo|kar|mein|main|kal|parso|chahiye|bhej|tha|thi|kya|kyun|aaj|"
               r"subah|shaam|dopahar|wapas|lenge|lunga|paas|ghar|abhi|bhaiya|jao|batao|sahi|theek)\b")


def detect_language(text, current):
    """Change language only on a clear signal, so 'ok' does not flip it."""
    if re.search(r"[\u0B80-\u0BFF]", text):
        return "ta"
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    words = re.findall(r"[a-z']+", text.lower())
    if HINGLISH.search(text):
        return "hinglish"
    if len(words) >= 3:
        return "en"
    return current


def is_yes(text):
    words = [w for w in re.split(r"[\s,.!।]+", text.lower()) if w]
    return (0 < len(words) <= 6 and any(w in YES_WORDS for w in words)
            and all(w in YES_WORDS or w in FILLER for w in words))


def parse_day(text, today):
    # "not tomorrow, the day after": drop negated clauses if another clause names a day.
    clauses = [c for c in re.split(r"[,.;।]|\bbut\b", text) if c.strip()]
    kept = [c for c in clauses if not NEGATED.search(c)]
    if len(kept) < len(clauses):
        for clause in kept:
            if any(rx.search(clause) for _, rx in DAY) or any(d in clause.lower() for d in WEEKDAYS):
                text = " ".join(kept)
                break
    for offset, rx in DAY:
        if rx.search(text):
            return today + timedelta(offset)
    low = text.lower()
    for i, name in enumerate(WEEKDAYS):
        if re.search(rf"\b{name}\b", low):
            return today + timedelta((i - today.weekday()) % 7)
    return None


def parse_slot(text):
    found = [name for name, rx in SLOT if rx.search(text)]
    return found[0] if len(found) == 1 else None


def parse_address(text):
    """Return any of pincode / bad_pincode / line1 / landmark found in text."""
    out = {}
    text = norm(text)
    runs = [m for m in PIN_RUN.finditer(text)]
    if runs:
        m = runs[-1]
        digits = m.group(1).replace(" ", "")
        if len(digits) == 6 and digits[0] != "0":
            out["pincode"] = digits
        else:
            out["bad_pincode"] = digits
        text = text[:m.start()] + text[m.end():]
        text = re.sub(r"(pin ?code|\bpin\b|पिनकोड|பின்கோடு)\s*(is|:)?", "", text, flags=re.I)
    text = LEAD_IN.sub("", text)
    parts, landmark = [], None
    for part in text.split(","):
        part = part.strip(" .।:-")
        part = re.sub(r"^(sorry|it is|हai)\b\s*|\s*\b(hai|है)$", "", part, flags=re.I).strip(" .।")
        if not part or part.lower() in ("sorry", "माफ़ कीजिए", "மன்னிக்கவும்", "it is"):
            continue
        timing = any(rx.search(part) for _, rx in DAY + SLOT) or part.lower().split(" ")[-1] in WEEKDAYS
        if timing and not re.search(r"\d", part):
            continue  # "Monday evening" is a delivery time, not part of the street
        hit = next((m for rx in LANDMARK if (m := rx.match(part))), None)
        if hit:
            landmark = hit.group(1).strip()
        else:
            parts.append(part)
    if landmark:
        out["landmark"] = landmark
    # A street line needs a comma-separated shape or an address word plus a number.
    anchored = landmark or "pincode" in out or "bad_pincode" in out
    numbered = any(re.search(r"\d", p) for p in parts)
    if parts and ((numbered and (len(parts) >= 2 or ADDRESS_HINT.search(parts[0]))) or (anchored and len(parts) >= 2)):
        out["line1"] = ", ".join(parts)
    return out


def looks_like_address(text):
    return bool(PIN_RUN.search(text) or (ADDRESS_HINT.search(text) and (re.search(r"\d", text) or "," in text)))


def read(text, today, expecting_address=False):
    """Return (intent, data). Safety intents are checked first."""
    t = norm(text)
    if OPT_OUT.search(t):
        return "opt_out", {}
    if ABUSE.search(t):
        return "abuse", {}
    if PROMISE.search(t):
        return "promise", {}
    if is_yes(t):
        return "yes", {}
    if OFF_TOPIC.search(t):
        return "off_topic", {}
    day, slot = parse_day(t, today), parse_slot(t)
    if looks_like_address(t) or (expecting_address and ("," in t or LANDMARK[0].match(t) or LANDMARK[1].match(t))):
        data = parse_address(t)
        if data:
            data.update({k: v for k, v in (("day", day), ("slot", slot)) if v})
            return "address", data
    if NO_ONLINE.search(t) and not (day or slot):
        return "unknown", {}  # refusing to pay online is not refusing the parcel
    if PREPAID.search(t) and not NO_ONLINE.search(t):
        return "prepaid", {}
    if RTO_STRONG.search(t) and not PRIOR_NEG.search(t):
        return "rto", {}
    if day or slot:
        return "reattempt", {"day": day, "slot": slot}
    if RTO_SOFT.search(t):
        return "rto", {}
    if NO.search(t):
        return "no", {}
    return "unknown", {}
