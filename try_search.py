"""Downloads the search model (once, about 490 MB) and shows how well it understands Arabic.

    python try_search.py
"""
import sys
import time

import embedding

sys.stdout.reconfigure(encoding="utf-8")

PASSAGES = [
    "ارتفعت الأمواج وضربت السفينة من كل جانب، والبحّارة يشدّون الحبال في الظلام.",
    "جلست الجدة قرب المدفأة تحكي للأطفال عن أيام شبابها في القرية.",
    "أعلن البنك المركزي رفع أسعار الفائدة للحد من التضخم.",
    "وقف القاضي وقرأ الحكم، فساد الصمت قاعة المحكمة.",
    "يا ليلُ طال البعدُ عن أحبابي، والقلبُ من شوقٍ إليهم ذابا.",
    "تُطهى العدس على نار هادئة مع الكمون والبصل المقلي.",
]
QUERIES = [  # none of these share the key words of the passage they should find
    ("عاصفة في عرض البحر", 0),
    ("ذكريات العائلة والطفولة", 1),
    ("الاقتصاد وغلاء المعيشة", 2),
    ("محاكمة المتهم", 3),
    ("الحنين إلى الحبيب الغائب", 4),
    ("وصفة طبخ", 5),
]

if not embedding.is_ready():
    print("Downloading the search model. You can stop with Ctrl+C and continue later.")
    embedding.start_download(lambda: None)
    while embedding.status()["state"] == "downloading":
        s = embedding.status()
        print(f"\r{s['downloaded_bytes'] / 1e6:6.0f} of {s['total_bytes'] / 1e6:.0f} MB", end="", flush=True)
        time.sleep(0.5)
    print()
    if not embedding.is_ready():
        sys.exit(f"❌ {embedding.status()['error']}. Run this again to continue from where it stopped.")

start = time.time()
passages = embedding.embed(PASSAGES)
print(f"Model loaded in {time.time() - start:.1f} s\n")
right = 0
for text, expected in QUERIES:
    scores = passages @ embedding.embed([text], query=True)[0]
    best = int(scores.argmax())
    right += best == expected
    print(f"{'✅' if best == expected else '❌'} {text}\n   → {PASSAGES[best]}  ({scores[best]:.2f})")
start = time.time()
embedding.embed([" ".join(PASSAGES)] * 32)
rate = 32 / (time.time() - start)
print(f"\n{right} of {len(QUERIES)} correct. Speed: {rate:.0f} passages a second, so a 300-page book takes about {900 / rate / 60:.1f} minutes.")
