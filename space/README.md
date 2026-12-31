---
title: Echo models
emoji: 📖
colorFrom: gray
colorTo: gray
sdk: gradio
sdk_version: 6.34.0
app_file: app.py
python_version: "3.12"
pinned: false
license: other
short_description: Search model and Arabic text classifier for Echo
---

The two models that [Echo](https://echo-mu-beryl.vercel.app), an Arabic writing desk, uses on phones:

- `embed`: BGE-M3 vectors (MIT)
- `classify`: type and genres of an Arabic passage, by [limit7/echo-arabert](https://huggingface.co/limit7/echo-arabert)

Nothing that is sent is stored. The code is built from [echo-helper](https://github.com/AdelRassoul/echo-helper).
