"""Compares search models on this computer: Arabic accuracy, speed and size.

    python compare_models.py

Each model is downloaded once (about 1.4 GB in all). Stop with Ctrl+C and run again to continue.
"""
import gc
import sqlite3
import sys
import time

import numpy as np

import embedding
from arabic import stems

sys.stdout.reconfigure(encoding="utf-8")

# (passage, a search that should find it). Passages come in groups on nearby
# subjects, and most searches describe the passage without using its words.
PAIRS = [
    # sea and travel
    ("ارتفعت الأمواج وضربت السفينة من كل جانب، والبحّارة يشدّون الحبال في الظلام.", "عاصفة في عرض البحر"),
    ("عاد الصيادون عند الفجر بشباك شبه فارغة، وجلسوا على الرصيف يرتقون ما تمزّق منها.", "رزق شحيح بعد ليلة عمل طويلة"),
    ("وقف على ظهر الباخرة يراقب أضواء بيروت وهي تصغر حتى ابتلعها الأفق.", "مهاجر يودّع مدينته"),
    ("تعطّلت الحافلة في منتصف الطريق الصحراوي، ولم يبقَ مع الركاب إلا قارورة ماء واحدة.", "مسافرون عالقون مهدّدون بالعطش"),
    # family
    ("جلست الجدة قرب المدفأة تحكي للصغار عن أيام شبابها في القرية.", "ذكريات العائلة والطفولة"),
    ("لم يكلّم أخاه منذ قُسمت الأرض بينهما، وكان يغيّر طريقه إن رآه قادمًا.", "خلاف على الميراث فرّق بين الإخوة"),
    ("وضعت المولودة على صدرها وبكت، ونسيت في لحظة تعب الشهور التسعة.", "فرحة الأم بطفلها الأول"),
    ("كان الأب يعود متأخرًا كل ليلة، فيجد الأولاد نائمين والعشاء باردًا على الطاولة.", "رجل يشغله العمل عن بيته"),
    # love and loss
    ("يا ليلُ طال البعدُ عن أحبابي، والقلبُ من شوقٍ إليهم ذابا.", "الحنين إلى الحبيب الغائب"),
    ("أعادت إليه الخاتم دون كلمة، وأغلقت الباب، وبقي هو واقفًا على الدرج.", "نهاية خطوبة"),
    ("ما زالت ترتّب سريره كل صباح، مع أن الحرب أخذته قبل عشر سنوات.", "أم لا تصدّق موت ابنها"),
    ("كتب لها مئة رسالة، ولم يرسل واحدة منها.", "عاشق خجول يخفي مشاعره"),
    # city and politics
    ("خرج الآلاف إلى الساحات يهتفون ضد الفساد، ورُفعت الأعلام فوق الجسور.", "احتجاجات شعبية على الحكومة"),
    ("أُغلقت مراكز الاقتراع عند السابعة مساءً وبدأ فرز الأصوات وسط حضور المراقبين.", "يوم الانتخابات"),
    ("انقطعت الكهرباء عن الحي كله، فأخرج الناس الشموع وجلسوا على الشرفات.", "ليلة بلا إنارة في المدينة"),
    ("هُدم البيت القديم ذو القناطر، وقام مكانه برج من زجاج لا يعرف أحد سكانه.", "ضياع التراث المعماري أمام العمران الحديث"),
    # money and work
    ("أعلن البنك المركزي رفع أسعار الفائدة للحد من التضخم.", "الاقتصاد وغلاء المعيشة"),
    ("صار الراتب لا يكفي حتى منتصف الشهر، فباعت أساورها واحدة بعد أخرى.", "أسرة تعاني من الفقر"),
    ("سلّمه المدير ظرفًا أبيض وقال إن الشركة لم تعد بحاجة إلى خدماته.", "موظف يُطرد من وظيفته"),
    ("بدأ بعربة صغيرة يبيع عليها العصير، واليوم يملك سلسلة من المتاجر.", "قصة نجاح من الصفر"),
    # law and crime
    ("وقف القاضي وقرأ الحكم، فساد الصمت القاعة.", "محاكمة المتهم"),
    ("وجد المحقق أثر حذاء موحلًا تحت النافذة، وزرًّا مقطوعًا على السجادة.", "أدلة في مسرح جريمة"),
    ("كان يعدّ الأيام بخطوط يحفرها على جدار الزنزانة.", "سجين ينتظر الحرية"),
    ("يلتزم المستأجر بدفع البدل في أول كل شهر، ولا يجوز له إشراك غيره في السكن.", "شروط عقد إيجار"),
    # science and health
    ("تدور الأرض حول الشمس في مدار إهليلجي، وميل محورها هو سبب تعاقب الفصول.", "لماذا يأتي الشتاء بعد الصيف"),
    ("يفرز البنكرياس الأنسولين الذي يساعد الخلايا على امتصاص السكر من الدم.", "كيف يحدث مرض السكري"),
    ("ينام النحل قليلًا، ويرقص ليدلّ رفاقه على مكان الزهور.", "طرق تواصل الحشرات فيما بينها"),
    ("تتعلم الشبكات العصبية من الأمثلة بتعديل أوزانها كلما أخطأت.", "كيف يعمل الذكاء الاصطناعي"),
    ("انتشر الوباء في الأحياء الفقيرة أولًا، وامتلأت المستشفيات في أسبوعين.", "تفشي مرض معدٍ"),
    # faith and thought
    ("استيقظ قبل الفجر وتوضأ بماء بارد، ثم وقف بين يدي ربه خاشعًا.", "صلاة الليل"),
    ("الصبر مفتاح الفرج، ومن استعجل الشيء قبل أوانه عوقب بحرمانه.", "حكمة عن التأنّي"),
    ("سأل التلميذ معلمه: هل نختار أفعالنا أم أنها كُتبت علينا قبل أن نولد؟", "الجدل حول القدر وحرية الإرادة"),
    ("رأى أفلاطون أن ما نبصره ظلال، وأن الحقيقة في عالم آخر لا تدركه الحواس.", "فلسفة يونانية عن الواقع والوهم"),
    # history and war
    ("دخل الفاتحون المدينة من بابها الشرقي بعد حصار دام أربعين يومًا.", "سقوط مدينة محاصرة"),
    ("حملوا المفاتيح معهم ظنًا أنهم عائدون بعد أسبوع، ومرّت سبعون سنة.", "لاجئون فقدوا وطنهم"),
    ("كان الورّاقون في بغداد ينسخون الكتب ليلًا ونهارًا، وللكتاب ثمن وزنه ذهبًا.", "ازدهار العلم في العصر العباسي"),
    # daily life
    ("يُطهى العدس على نار هادئة مع الكمون والبصل المقلي.", "وصفة طبخ"),
    ("سجّل الهدف في الدقيقة الأخيرة، فانفجر المدرج بالصراخ.", "فوز مثير في مباراة كرة قدم"),
    ("كلما جلس أمام الورقة البيضاء هربت منه الكلمات، فأطفأ المصباح ونام.", "كاتب عاجز عن الكتابة"),
    ("غطّى الثلج أشجار الأرز، ولم يُسمع في الجبل إلا صوت الريح.", "هدوء الطبيعة في الشتاء"),
]
PASSAGES = [p for p, _ in PAIRS]
QUERIES = [q for _, q in PAIRS]


def ranks(order):
    """Where each search found its own passage: 1 is the first result."""
    return [list(row).index(i) + 1 for i, row in enumerate(order)]


def word_orders():
    """The helper's word search on the same passages, best first."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE w USING fts5(stems)")
    db.executemany("INSERT INTO w (rowid, stems) VALUES (?, ?)", [(i + 1, " ".join(stems(p))) for i, p in enumerate(PASSAGES)])
    out = []
    for q in QUERIES:
        terms = " OR ".join(f'"{t}"' for t in dict.fromkeys(stems(q)))
        out.append([r[0] - 1 for r in db.execute("SELECT rowid FROM w WHERE w MATCH ? ORDER BY bm25(w)", (terms,))] if terms else [])
    return out


def merged(by_meaning, by_word):
    """Same rule as /library/search."""
    out = []
    for meaning, word in zip(by_meaning, by_word):
        score = {}
        for ranking in (list(meaning)[:30], word):
            for rank, i in enumerate(ranking):
                score[i] = score.get(i, 0) + 1 / (60 + rank)
        out.append(sorted(range(len(PASSAGES)), key=lambda i: -score.get(i, 0)))
    return out


def download():
    if embedding.is_ready():
        return True
    embedding.start_download(lambda: None)
    while embedding.status()["state"] == "downloading":
        s = embedding.status()
        print(f"\r   downloading {s['downloaded_bytes'] / 1e6:5.0f} of {s['total_bytes'] / 1e6:.0f} MB", end="", flush=True)
        time.sleep(0.5)
    print("\r" + " " * 50, end="\r")
    if not embedding.is_ready():
        print(f"   ❌ {embedding.status()['error']}. Run this again to continue from where it stopped.")
    return embedding.is_ready()


def main():
    by_word = word_orders()
    report = []
    for name in embedding.MODELS:
        embedding.use(name)
        print(f"\n■ {name}")
        if not download():
            continue
        try:
            passages = np.vstack([embedding.embed(PASSAGES[i:i + 8]) for i in range(0, len(PASSAGES), 8)])
            queries = np.vstack([embedding.embed([q], query=True) for q in QUERIES])
            page = [" ".join(PASSAGES[i:i + 7]) for i in range(0, 32)]  # about as long as a real passage
            page = (page * 2)[:32]
            start = time.time()
            for i in range(0, 32, embedding.BATCH):
                embedding.embed(page[i:i + embedding.BATCH])
            rate = 32 / (time.time() - start)
        except Exception as e:
            print(f"   ❌ Could not run: {e}")
            continue
        scores = queries @ passages.T
        order = np.argsort(-scores, axis=1)
        alone, both = ranks(order), ranks(merged(order, by_word))
        other = scores[~np.eye(len(PASSAGES), dtype=bool)]
        for i, r in enumerate(alone):
            if r > 1:
                print(f"   ✗ {QUERIES[i]}  (found at place {r})")
        n = len(PAIRS)
        size = sum(f.stat().st_size for f in embedding.MODEL_DIR.glob("*") if f.is_file()) / 1e6
        report.append(f"{name:28}{sum(r == 1 for r in alone):4}/{n}{sum(r <= 3 for r in alone):7}/{n}{sum(r == 1 for r in both):10}/{n}"
                      f"{rate:10.1f}/s{900 / rate / 60:9.1f} min{size:8.0f} MB   {np.diag(scores).mean():.2f} / {other.mean():.2f} / {np.percentile(other, 99):.2f}")
        embedding._loaded = None
        gc.collect()
    print(f"\n{'model':28}{'first':>7}{'top 3':>10}{'with words':>13}{'speed':>12}{'300 pages':>13}{'size':>11}   scores: right / other / highest other")
    print("\n".join(report))


if __name__ == "__main__":
    main()
