# Third-party notices

## Bundled fonts

The Android app bundles the following typefaces in `app/src/main/res/font/`, each
licensed under the SIL Open Font License, Version 1.1 (https://openfontlicense.org).

- **Hanken Grotesk** (`hanken_grotesk.ttf`). Copyright The Hanken Grotesk Project
  Authors (https://github.com/nabase/hanken-grotesk).
- **Fraunces** (`fraunces.ttf`, `fraunces_italic.ttf`). Copyright The Fraunces Project
  Authors (https://github.com/undercasetype/Fraunces).

The Open Font License permits bundling and redistribution with the application. The
fonts are not sold on their own and are not the subject of the AGPL license that covers
the rest of this repository.

## Speech recognizer vocabulary

`scripts/fetch-sherpa-models.sh` stages `app/src/main/assets/stt-en/bpe.vocab`, which the
on-device recognizer uses to encode its command and contact-name hotwords. It is not committed;
the script generates it at fetch time and checks its sha256.

- The vocabulary is derived from the `bpe.model` of the speech model's own training run,
  [marcoyang/icefall-libri-giga-pruned-transducer-stateless7-streaming-2023-04-04](https://huggingface.co/marcoyang/icefall-libri-giga-pruned-transducer-stateless7-streaming-2023-04-04)
  (`data/lang_bpe_500/bpe.model`), licensed under the Apache License, Version 2.0, the same
  terms as the `sherpa-onnx-streaming-zipformer-en-2023-06-21` model it belongs to.
- It is written with the logic of sherpa-onnx's
  [`scripts/export_bpe_vocab.py`](https://github.com/k2-fsa/sherpa-onnx/blob/v1.13.3/scripts/export_bpe_vocab.py)
  (v1.13.3), Copyright 2024 Xiaomi Corp. (author Wei Kang), licensed under the Apache License, Version 2.0
  (https://www.apache.org/licenses/LICENSE-2.0).
