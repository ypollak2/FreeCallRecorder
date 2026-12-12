#!/usr/bin/env python3
"""Aligner and PcmConverter (windows/recorder.py) with a fake clock: no audio, no threads.

The Aligner is what keeps `them` on the same clock as `me` when WASAPI loopback delivers no
packets during silence. Every assertion here is in frames at a known rate, so an off-by-a-
chunk error shows up exactly.
"""

import array
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import helpers  # noqa: E402,F401  (puts windows/ on sys.path)
from recorder import Aligner, PcmConverter  # noqa: E402

R = 1000                  # 1 kHz keeps the arithmetic readable: 1 frame = 1 ms
T0 = 500.0                # monotonic clocks start anywhere


def chunk(frames, channels=1, value=7):
    return array.array("h", [value] * frames * channels).tobytes()


def total(parts):
    return sum(len(p) for p in parts)


def frames_of(parts, channels=1):
    return total(parts) // (2 * channels)


def zero_frames_before_data(parts, channels=1):
    """How many zero frames were emitted before the first non-zero chunk."""
    n = 0
    for p in parts:
        if p.strip(b"\x00"):
            return n
        n += len(p) // (2 * channels)
    return n


class AlignerTest(unittest.TestCase):
    def test_steady_stream_is_passed_through_unpadded(self):
        a = Aligner(R, 1, T0)
        out = []
        for k in range(1, 101):              # 100 chunks of 20 ms, each stamped at its end
            out += a.feed(chunk(20), T0 + k * 0.020)
        self.assertEqual(frames_of(out), 2000)
        self.assertEqual((a.real_frames, a.padded_frames), (2000, 0))

    def test_first_chunk_of_a_late_stream_is_placed_at_its_time(self):
        a = Aligner(R, 1, T0)
        out = a.feed(chunk(20), T0 + 0.270)  # device opened 250 ms after t0
        self.assertEqual(zero_frames_before_data(out), 250)
        self.assertEqual(a.written, 270)

    def test_loopback_gap_is_padded_so_later_audio_keeps_its_offset(self):
        a = Aligner(R, 1, T0)
        out = []
        for k in range(1, 26):               # 0.0 - 0.5 s delivered
            out += a.feed(chunk(20), T0 + k * 0.020)
        # nothing played 0.5 - 1.5 s: WASAPI loopback sends no packets at all
        mark = a.written
        resumed = a.feed(chunk(20, value=99), T0 + 1.520)
        self.assertEqual(mark, 500)
        self.assertEqual(zero_frames_before_data(resumed), 1000)
        self.assertEqual(a.written, 1520)    # the resumed chunk sits at 1.500-1.520 s

    def test_jitter_within_tolerance_is_not_padded(self):
        a = Aligner(R, 1, T0)
        a.feed(chunk(20), T0 + 0.020)
        out = a.feed(chunk(20), T0 + 0.040 + 0.090)    # 90 ms late: jitter, not a gap
        self.assertEqual(zero_frames_before_data(out), 0)
        self.assertEqual(a.padded_frames, 0)

    def test_gap_just_over_tolerance_is_padded(self):
        a = Aligner(R, 1, T0)
        a.feed(chunk(20), T0 + 0.020)
        out = a.feed(chunk(20), T0 + 0.040 + 0.150)
        self.assertEqual(zero_frames_before_data(out), 150)

    def test_slow_device_clock_is_corrected_by_padding(self):
        a = Aligner(R, 1, T0)
        # the device delivers 19 frames per 20 ms of wall clock (5 % slow)
        for k in range(1, 401):
            a.feed(chunk(19), T0 + k * 0.020)
        lag = 8000 - a.written
        self.assertLessEqual(lag, 100 + 19)  # never more than tolerance behind
        self.assertGreater(a.padded_frames, 0)

    def test_fast_device_clock_is_not_trimmed(self):
        a = Aligner(R, 1, T0)
        for k in range(1, 101):
            a.feed(chunk(21), T0 + k * 0.020)
        self.assertEqual(a.written, 2100)    # long, never cut: merge uses start offsets
        self.assertEqual(a.padded_frames, 0)

    def test_tick_grows_an_idle_track_behind_now_and_resync_places_next_chunk(self):
        a = Aligner(R, 1, T0, tick_lag=1.0)
        a.feed(chunk(20), T0 + 0.020)
        self.assertEqual(a.tick(T0 + 0.5), [])           # within the lag: nothing yet
        out = a.tick(T0 + 3.0)
        self.assertEqual(frames_of(out), 2000 - 20)      # up to now - 1 s
        resumed = a.feed(chunk(20, value=5), T0 + 3.420)
        self.assertEqual(zero_frames_before_data(resumed), 3400 - 2000)
        self.assertEqual(a.written, 3420)

    def test_late_chunk_inside_tick_lag_still_lands_on_time(self):
        a = Aligner(R, 1, T0, tick_lag=1.0)
        a.feed(chunk(20), T0 + 0.020)
        a.tick(T0 + 0.300)                               # a stalled thread: nothing for 300 ms
        self.assertEqual(a.written, 20)                  # the tick did not pad over it
        late = a.feed(chunk(20, value=3), T0 + 0.040)    # captured long ago, arrives now
        self.assertEqual(zero_frames_before_data(late), 0)
        self.assertEqual(a.written, 40)

    def test_pad_to_stop_time_makes_tracks_equal_length(self):
        me, them = Aligner(R, 1, T0), Aligner(48, 2, T0)
        for k in range(1, 101):
            me.feed(chunk(20), T0 + k * 0.020)           # 2.0 s of mic
        them.feed(chunk(2, channels=2), T0 + 0.300)      # one packet, then silence
        stop = T0 + 4.0
        me.pad_to(stop)
        them.pad_to(stop)
        self.assertEqual(me.written / me.rate, 4.0)
        self.assertEqual(them.written / them.rate, 4.0)

    def test_pad_to_never_shortens(self):
        a = Aligner(R, 1, T0)
        a.feed(chunk(500), T0 + 0.5)
        self.assertEqual(a.pad_to(T0 + 0.2), [])
        self.assertEqual(a.written, 500)

    def test_stereo_bytes_per_frame(self):
        a = Aligner(R, 2, T0)
        out = a.feed(chunk(10, channels=2), T0 + 0.210)
        self.assertEqual(total(out), (200 + 10) * 4)

    def test_partial_frame_bytes_are_dropped_not_misaligned(self):
        a = Aligner(R, 2, T0)
        a.feed(chunk(10, channels=2) + b"\x01", T0 + 0.010)
        self.assertEqual(a.written, 10)

    def test_huge_gap_comes_out_in_bounded_chunks(self):
        a = Aligner(R, 1, T0)
        out = a.feed(chunk(1), T0 + 3600.001)            # an hour of silence
        self.assertEqual(frames_of(out), 3600 * R + 1)
        self.assertLessEqual(max(len(p) for p in out), R * 2)


class PcmConverterTest(unittest.TestCase):
    def samples(self, data):
        a = array.array("h")
        a.frombytes(data)
        return list(a)

    def test_same_format_round_trip(self):
        c = PcmConverter(48000, 1, 48000, 1)
        data = array.array("h", [1, -2, 3, 32767, -32768]).tobytes()
        self.assertEqual(c.convert(data), data)

    def test_stereo_to_mono_averages(self):
        c = PcmConverter(1000, 2, 1000, 1)
        data = array.array("h", [100, 300, -50, -150, 32767, 32767]).tobytes()
        self.assertEqual(self.samples(c.convert(data)), [200, -100, 32767])

    def test_mono_to_stereo_duplicates(self):
        c = PcmConverter(1000, 1, 1000, 2)
        self.assertEqual(self.samples(c.convert(array.array("h", [5, 6]).tobytes())),
                         [5, 5, 6, 6])

    def test_downsample_halves_length_across_chunks(self):
        c = PcmConverter(48000, 1, 24000, 1)
        n = 0
        for _ in range(10):
            n += len(c.convert(array.array("h", range(480)).tobytes())) // 2
        self.assertAlmostEqual(n, 2400, delta=2)

    def test_upsample_44100_to_48000_keeps_duration(self):
        c = PcmConverter(44100, 2, 48000, 2)
        frames = 0
        for _ in range(100):                             # 1 s in 10 ms chunks
            frames += len(c.convert(bytes(441 * 4))) // 4
        self.assertAlmostEqual(frames, 48000, delta=3)

    def test_interpolation_is_linear(self):
        c = PcmConverter(1000, 1, 2000, 1)
        out = self.samples(c.convert(array.array("h", [0, 100, 200]).tobytes()))
        self.assertEqual(out[:5], [0, 50, 100, 150, 200][:len(out[:5])])


if __name__ == "__main__":
    unittest.main(verbosity=1)
