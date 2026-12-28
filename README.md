# Echo local helper

Runs on your own computer and keeps all Echo data in the `Echo` folder in your home directory.

## Run

```
pip install -r requirements.txt
python main.py
```

Leave the window open while you use Echo. Check: http://127.0.0.1:8731/health shows `"status":"ok"`.

## Test

With the helper running, in a second terminal:

```
python test_local.py
```

The tests use a separate test user, not your own projects. `python test_library.py` tests the library in a throwaway folder and doesn't need the helper running.

## Search model

Library search needs a model that is downloaded once (about 490 MB) and then works offline:

```
python compare_models.py
```

The endpoints are described in `API.md`. When the database format changes, a dated backup (`echo_local.v2.….bak.db`) is saved in the `Echo` folder first.
