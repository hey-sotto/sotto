# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

import builtins
import contextlib
import ctypes
import struct
import threading

import numpy as np
import pytest

from recognizer.opus import (
    LibopusUnavailable,
    OpusDecodeError,
    OpusStreamDecoder,
    get_libopus,
    load_libopus,
    packet_samples,
)

from .oggtools import opus_packets


def test_packet_samples_from_toc():
    # SILK wideband 20 ms, one frame: config 9, code 0
    assert packet_samples(bytes([(9 << 3) | 0]) + b"x") == 960
    # CELT fullband 10 ms, code 1 (two frames)
    assert packet_samples(bytes([(18 << 3) | 1]) + b"xx") == 960


def test_decoder_returns_48k_mono_int16_for_each_packet():
    head, packets = opus_packets("speech.opus")
    dec = OpusStreamDecoder(head)
    total = 0
    for p in packets:
        pcm = dec.decode(p)
        assert pcm.dtype == np.int16 and pcm.ndim == 1
        total += len(pcm)
    assert total == sum(packet_samples(p) for p in packets)
    assert dec.sample_rate == 48000
    assert dec.pre_skip > 0


def test_decoder_rejects_garbage():
    head, _ = opus_packets("speech.opus")
    dec = OpusStreamDecoder(head)
    with pytest.raises(OpusDecodeError):
        dec.decode(b"\xff\xff\xff\xff\xff")


def _head(channels: int = 1, rate: int = 16000, pre_skip: int = 312) -> bytes:
    return b"OpusHead" + bytes([1, channels]) + struct.pack("<HIhB", pre_skip, rate, 0, 0)


def test_zero_length_packet_is_rejected():
    head, _ = opus_packets("speech.opus")
    with pytest.raises(OpusDecodeError):
        OpusStreamDecoder(head).decode(b"")


def test_oversized_packet_is_rejected_without_decoding():
    head, _ = opus_packets("speech.opus")
    with pytest.raises(OpusDecodeError):
        OpusStreamDecoder(head).decode(b"\x08" + b"\x00" * 70000)


def test_packet_longer_than_120_ms_is_rejected():
    head, _ = opus_packets("speech.opus")
    # code 3, 60 frames of 2.5 ms would be 150 ms
    with pytest.raises(OpusDecodeError):
        OpusStreamDecoder(head).decode(bytes([(16 << 3) | 3, 60]) + b"\x00" * 60)


def test_corrupt_packets_never_crash_and_decoder_stays_usable():
    head, packets = opus_packets("speech.opus")
    dec = OpusStreamDecoder(head)
    rng = np.random.default_rng(7)
    for _ in range(300):
        junk = bytes(rng.integers(0, 256, int(rng.integers(1, 40)), dtype=np.uint8))
        try:
            pcm = dec.decode(junk)
        except OpusDecodeError:
            continue
        assert pcm.dtype == np.int16
    assert len(dec.decode(packets[10])) == packet_samples(packets[10])


def test_truncated_packet_raises_or_decodes_but_never_crashes():
    head, packets = opus_packets("speech.opus")
    dec = OpusStreamDecoder(head)
    for cut in (1, 2, 3, len(packets[10]) // 2):
        with contextlib.suppress(OpusDecodeError):
            dec.decode(packets[10][:cut])


def test_double_close_is_safe_and_decode_after_close_fails():
    head, packets = opus_packets("speech.opus")
    dec = OpusStreamDecoder(head)
    dec.close()
    dec.close()
    with pytest.raises(OpusDecodeError):
        dec.decode(packets[0])


def test_close_frees_the_native_decoder_exactly_once(monkeypatch):
    head, _ = opus_packets("speech.opus")
    lib = get_libopus()
    destroyed = []
    real = lib.opus_decoder_destroy

    class Spy:
        def __init__(self, fn):
            self.fn = fn

        def __call__(self, ptr):
            destroyed.append(ptr)
            return self.fn(ptr)

    monkeypatch.setattr(lib, "opus_decoder_destroy", Spy(real))
    dec = OpusStreamDecoder(head)
    dec.close()
    dec.close()
    del dec
    assert len(destroyed) == 1


def test_stereo_and_bad_heads_are_rejected():
    with pytest.raises(OpusDecodeError):
        OpusStreamDecoder(_head(channels=2))
    with pytest.raises(OpusDecodeError):
        OpusStreamDecoder(b"OpusTags" + b"\x00" * 20)
    with pytest.raises(OpusDecodeError):
        OpusStreamDecoder(b"OpusHead")


def test_input_rate_in_the_head_does_not_change_the_output_rate():
    _, packets = opus_packets("speech.opus")
    dec = OpusStreamDecoder(_head(rate=44100, pre_skip=100))
    assert dec.sample_rate == 48000 and dec.pre_skip == 100
    assert len(dec.decode(packets[10])) == 960


def test_one_decoder_per_thread_runs_concurrently():
    head, packets = opus_packets("speech.opus")
    out: list[int] = []

    def work():
        dec = OpusStreamDecoder(head)
        out.append(sum(len(dec.decode(p)) for p in packets))

    threads = [threading.Thread(target=work) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(set(out)) == 1 and len(out) == 4


def test_decode_opens_no_file_for_writing(monkeypatch):
    head, packets = opus_packets("speech.opus")
    real_open = builtins.open

    def spy(file, mode="r", *a, **k):
        if any(c in mode for c in "wax+"):
            raise AssertionError(f"write open during decode: {file}")
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", spy)
    dec = OpusStreamDecoder(head)
    for p in packets:
        dec.decode(p)
    dec.close()


# -- locating libopus ---------------------------------------------------------------------


def test_env_path_is_tried_first_and_a_bad_one_is_an_error_not_a_fallback(tmp_path):
    bogus = tmp_path / "nope.dylib"
    with pytest.raises(LibopusUnavailable) as exc:
        load_libopus({"SOTTO_RECOGNIZER_LIBOPUS": str(bogus)}, finder=lambda _: "libopus.so.0")
    assert "SOTTO_RECOGNIZER_LIBOPUS" in str(exc.value)


def test_frozen_directory_is_tried_before_the_system_search(tmp_path):
    seen = []

    def finder(name):
        seen.append(name)
        return None

    (tmp_path / "libopus.dylib").write_bytes(b"not a library")
    with pytest.raises(LibopusUnavailable):
        load_libopus({}, frozen_dirs=[tmp_path], finder=finder)
    # A broken bundled copy is an error too; the system search is never reached.
    assert seen == []


def test_system_search_is_the_last_resort_and_none_found_is_a_clear_error():
    with pytest.raises(LibopusUnavailable) as exc:
        load_libopus({}, frozen_dirs=[], finder=lambda _: None)
    assert "libopus" in str(exc.value)


def test_a_real_library_loads_through_the_env_path():
    lib = get_libopus()
    path = lib._name
    loaded = load_libopus({"SOTTO_RECOGNIZER_LIBOPUS": path})
    assert isinstance(loaded, ctypes.CDLL)
