# Test fixtures

All files are synthetic. No third-party speech is committed. They are Ogg Opus, 16 kHz
mono, 20 ms frames, about 100 ms per Ogg page, 24 kbps.

- `speech.opus` (about 5 KB, 1.6 s): the macOS `say` voice reading "set a timer for ten
  minutes".
- `silence.opus` (under 1 KB, 1 s): digital silence.

Regenerate with macOS `say` and ffmpeg (libopus):

```sh
say -v Samantha -o speech.aiff "set a timer for ten minutes"
ffmpeg -y -i speech.aiff -ar 16000 -ac 1 -c:a libopus -b:a 24k -frame_duration 20 \
  -application voip -page_duration 100000 speech.opus
ffmpeg -y -f lavfi -i anullsrc=r=16000:cl=mono -t 1 -c:a libopus -b:a 24k \
  -frame_duration 20 -application voip -page_duration 100000 silence.opus
```

Tests build every other stream (gaps, DTX update packets, oversize timelines) from these
packets with `tests/oggtools.py`. A DTX update packet is a single TOC byte (`0x48`), and a
silent gap is expressed as extra granule position between pages, the way a DTX encoder
leaves it.

`phone-framed.opus` (about 5 KB) is the packets of `speech.opus` framed by the phone's
`OggOpusWriter` (serial `0x534F5454`, pre-skip 312, five packets a page). The phone's
`PhoneFramedFixtureTest` rebuilds it byte for byte; `test_phone_framing.py` decodes it. Rewrite it with
`SOTTO_REGEN_FIXTURE=1 ./gradlew :app:testDebugUnitTest --tests '*PhoneFramedFixtureTest'` in `app/`.
