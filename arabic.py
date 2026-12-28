"""Arabic text handling shared by search and the writing helpers."""
import re
import unicodedata

WORD = re.compile(r"[\u0621-\u063a\u0641-\u064a\u0671-\u06d3]+|[A-Za-z0-9]+")
PREFIXES = ("وبال", "فبال", "وال", "فال", "بال", "كال", "ولل", "فلل", "لل", "ال")
SUFFIXES = ("اتها", "اتهم", "هما", "كما", "ات", "ون", "ين", "ان", "ها", "هم", "هن", "نا", "يه", "ه", "ي")
STOP = set("في من على الى عن ان إن أن لا ما لم لن قد هو هي هم كان كانت هذا هذه ذلك تلك التي الذي ثم او أو كل بعد قبل مع بين كما حتى اذا إذا ولا وما لكن غير".split())


def normalize(text):
    """Drops vowel marks and stretching, so كَتَبَ and كتب search alike."""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def fold(word):
    """Hamza, taa marbuta and alef maqsura vary in everyday typing."""
    return re.sub("[أإآٱ]", "ا", word).replace("ى", "ي").replace("ة", "ه")


def stem(word):
    """A light stem: السفينة، والسفينة and سفينتها meet at سفين. At least three letters stay."""
    w = fold(word)
    for p in PREFIXES:
        if w.startswith(p) and len(w) - len(p) >= 3:
            w = w[len(p):]
            break
    else:
        if w[:1] in "وف" and len(w) >= 5:
            w = w[1:]
    for s in SUFFIXES:
        if w.endswith(s) and len(w) - len(s) >= 3:
            w = w[:-len(s)]
            break
    if w.endswith("ت") and len(w) >= 5:  # سفينتها -> سفينت -> سفين
        w = w[:-1]
    return w


_STOP = {fold(w) for w in STOP}


def stems(text):
    return [stem(w.lower()) for w in WORD.findall(normalize(text)) if fold(w) not in _STOP and len(w) > 1]
