"""Which small model finishes an Arabic sentence best, on an ordinary processor? Prints; keeps nothing."""
import time
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

PROMPTS = [
    "في آخر الشارع، جلس الرجل العجوز على", "كانت المدينة تستيقظ ببطء، والضوء يتسلل من", "فتح الباب ببطء، ثم",
    "لم يكن أحد يعرف أن الحارس", "نظرت إليه طويلًا قبل أن", "كان الليل طويلًا، ولم", "رفع رأسه نحو السماء و",
    "قالت له بصوت منخفض:", "منذ أن رحل أبي،", "أغلق الكتاب ووضعه على", "كنت أمشي في الطريق حين", "يونس يعدّ المصابيح كل ليلة. وفي تلك الليلة، انطفأ",
    "تتناول هذه الدراسة أثر", "أشعر أحيانًا أن"]
torch.set_num_threads(4)
for name in ("aubmindlab/aragpt2-base", "aubmindlab/aragpt2-medium", "Qwen/Qwen3-0.6B-Base", "Qwen/Qwen2.5-0.5B", "onnx-community/gemma-3-270m-ONNX", "unsloth/gemma-3-270m"):
    try:
        tok = AutoTokenizer.from_pretrained(name)
        model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32).eval()
    except Exception as e:
        print("==", name, "skipped:", str(e)[:150].replace("\n", " "), flush=True)
        continue
    print(f"== {name}: {sum(p.numel() for p in model.parameters()) / 1e6:.0f}M parameters", flush=True)
    total = made = 0
    for p in PROMPTS:
        ids = tok(p, return_tensors="pt").input_ids
        if tok.eos_token_id is not None and ids[0, -1] == tok.eos_token_id:
            ids = ids[:, :-1]
        t = time.time()
        with torch.no_grad():
            out = model.generate(ids, attention_mask=torch.ones_like(ids), max_new_tokens=14, num_beams=3, num_return_sequences=2, no_repeat_ngram_size=3,
                                 pad_token_id=tok.pad_token_id or tok.eos_token_id or 0, output_scores=True, return_dict_in_generate=True)
        total += time.time() - t
        made += 14
        texts = [tok.decode(s[ids.shape[1]:], skip_special_tokens=True).replace("\n", " / ") for s in out.sequences]
        print(f"   {p} ⟶ " + "  ‖  ".join(f"{x} ({s:.2f})" for x, s in zip(texts, out.sequences_scores)), flush=True)
    print(f"   {total / made * 1000:.0f} ms a token with 3 beams", flush=True)
