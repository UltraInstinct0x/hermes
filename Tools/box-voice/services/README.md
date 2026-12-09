# box-voice services

Resident loopback services the plugin talks to. Files here are templates; nothing is deployed from the repo automatically.

## nemotron-stt (127.0.0.1:8853)

Nemotron 3.5 ASR streaming 0.6B (sherpa-onnx INT8 transducer, TR/EN). Same wire protocol as `zipformer-stt`
(see the header of `nemotron_server.py`), plus an optional first `L` frame carrying the language (`tr`, `en`).
Selected by config alone: `stt.provider: nemotron`.

### Install (on the box)

```
mkdir -p /home/ubuntu/nemotron-stt
cp Tools/box-voice/services/nemotron_server.py /home/ubuntu/nemotron-stt/
sudo cp Tools/box-voice/services/nemotron-stt.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now nemotron-stt
journalctl -u nemotron-stt -n 20 --no-pager     # expect "model loaded + warm in ..s"
```

Deploy the plugin (`__init__.py`) as usual so the `nemotron` provider exists, then set `stt.provider: nemotron`
in the voice profile and restart that gateway.

### Verify

```
python3 Tools/box-voice/services/probe_stt.py sample.wav --port 8853 --language tr --show
python3 Tools/box-voice/services/probe_stt.py sample.wav --port 8851      # zipformer, for comparison
```

### Rollback

```
sudo systemctl disable --now nemotron-stt
```

then set `stt.provider: zipformer` in the voice profile and restart that gateway.

## supertonic-tts (127.0.0.1:8854)

Supertonic 3 (31 languages, ONNX, 44.1 kHz), streamed sentence by sentence: the package has no streaming API, so the
service sends each sentence as soon as it is synthesized. Same wire protocol as `ema-tts` (see the header of
`supertonic_server.py`), plus optional `voice` (F1-F5, M1-M5) and `lang` (`tr`, `en`, ...; absent = the model decides).
Style tags such as `<laugh>` are passed through to the model. Selected by config alone: `tts.provider: supertonic`.
Quality/speed knob: `--steps` (measured on the box, real-time factor: 12 = 0.89, 8 = 0.68, 5 = 0.46, 3 = 0.28; default 5).

### Install (on the box)

```
mkdir -p /home/ubuntu/supertonic-tts && cd /home/ubuntu/supertonic-tts
python3 -m venv .venv && .venv/bin/pip install supertonic          # the model downloads from Hugging Face on first run
cp Tools/box-voice/services/supertonic_server.py /home/ubuntu/supertonic-tts/
sudo cp Tools/box-voice/services/supertonic-tts.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now supertonic-tts
journalctl -u supertonic-tts -n 20 --no-pager     # expect "model loaded + warm in ..s"
```

Then set `tts.provider: supertonic` in the voice profile and restart that gateway.

### Verify

```
python3 Tools/box-voice/services/probe_tts.py "Merhaba, bugun hava cok guzel. Sana bir sey gostereyim mi?" --port 8854 --lang tr --out /tmp/st.wav
python3 Tools/box-voice/services/probe_tts.py "Merhaba, bugun hava cok guzel." --port 8852     # ema, for comparison
```

### Rollback

Set `tts.provider: ema` in the voice profile and restart that gateway; `sudo systemctl disable --now supertonic-tts` frees the memory.
