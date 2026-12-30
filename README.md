# Echo local helper

Runs on your own computer and keeps all Echo data in the `Echo` folder in your home directory.

## Install (Windows)

Download [EchoSetup.exe](https://github.com/AdelRassoul/echo-helper/releases/latest/download/EchoSetup.exe) and run it. It needs no administrator and no Python, starts with Windows, and shows an icon near the clock. The program is not signed, so Windows may show a blue warning the first time: *More info*, then *Run anyway*.

Removing it from Windows settings leaves the `Echo` folder with your work.

## Run from the code

```
pip install -r requirements.txt
python main.py
```

GitHub builds the installer (`installer/`, `.github/workflows/windows.yml`), installs it on a clean Windows, uses it, removes it, and publishes it when the version in `main.py` is new.

## Test

With the helper running, in a second terminal:

```
python test_local.py
```

The tests use a separate test user, not your own projects. `python test_library.py` tests the library in a throwaway folder and doesn't need the helper running.

## Search model

Library search uses BGE-M3 (compressed, 586 MB). The app downloads it once, then it works offline.

It was chosen by running `python compare_models.py`: 40 Arabic passages and 40 searches that mostly describe a passage without using its words. Results on an Intel i7-10510U laptop, 28 December 2026:

| Model | Right passage first | In the first three | Passages a second | 300-page book | Size |
|---|---|---|---|---|---|
| multilingual-e5-small | 15 of 40 | 27 of 40 | 9.7 | 1.5 min | 487 MB |
| gte-multilingual-base, int8 | 25 of 40 | 30 of 40 | 3.4 | 4.4 min | 357 MB |
| **bge-m3, int8** | **28 of 40** | **37 of 40** | 2.2 | 6.8 min | 586 MB |

The set is small and was written for this project, so it compares the models with each other; it is not a general score.

The endpoints are described in `API.md`. When the database format changes, a dated backup (`echo_local.v2.….bak.db`) is saved in the `Echo` folder first.

## Language data
`language/ar.db` (12 MB) holds counts of Arabic words and of which words follow which, made by `tools/build_language.py` on GitHub from Arabic Wikipedia and Wikisource (CC BY-SA 4.0, through Hugging Face's `wikimedia` datasets) and film subtitles ([OPUS OpenSubtitles](https://opus.nlpl.eu/)). It holds no sentences from them.

## Spelling
`language/ar.aff` and `language/spelling.db` are the Arabic dictionary of the [Ayaspell project](http://ayaspell.sourceforge.net/), taken from [LibreOffice's copy](https://github.com/LibreOffice/dictionaries/tree/master/ar) and stored for lookup on disk by `tools/build_spelling.py`. The rules are read by [spylls](https://github.com/zverok/spylls) (MPL 2.0). The corrections are Echo's own (`spelling.py`).
