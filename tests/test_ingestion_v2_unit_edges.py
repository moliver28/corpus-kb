"""Unit edges for the #791 v2 ingestion helpers (diff-cover repair).

Covers the pure-logic branches the lane coverage census leaves open:
budget hard-split, option coercion, window rebalance/pack edges, and the
JSON transcript parser's format fallbacks. No services: everything is
in-process and deterministic.
"""

from __future__ import annotations

import json

from corpus_kb.domain.transcript import TurnSpec
from corpus_kb.ingestion.strategies.transcript_budget import split_to_budget
from corpus_kb.ingestion.strategies.transcript_options import (
    _float,
    _int,
    _text,
    _transcript_block,
)
from corpus_kb.ingestion.strategies.transcript_windows import (
    _copy_turn,
    _title_from_path,
    _unique_speakers,
    resolve_context_header,
)
from corpus_kb.research.transcript_json import (
    _find_segments,
    _json_safe,
    _parse_time,
    _segment_speaker,
    _segment_text,
    _segment_time,
    _speaker_map,
    parse_json_transcript,
)


def _turn(text: str, seq: int = 0, speaker: str = "A") -> TurnSpec:
    return TurnSpec(seq=seq, speaker=speaker, text=text)


class TestBudgetSplit:
    def test_hard_split_carries_warn_lines_and_role(self) -> None:
        big = _turn("word " * 3000)  # way past TOKEN_BUDGET_CHARS
        warnings: list[str] = []
        parts = split_to_budget([big], warnings, config=None)
        assert warnings and "hard-split" in warnings[0]
        joined = "".join(piece[0].text for piece in parts)
        assert joined == big.text  # slices re-concatenate byte-for-byte
        assert len(parts) > 1  # actually split, not one giant piece
        assert all(piece[0].seq == big.seq for piece in parts)

    def test_empty_subset_returns_one_empty_group(self) -> None:
        assert split_to_budget([], []) == [[]]

    def test_grouping_breaks_on_budget_overflow(self) -> None:
        words = "a b c d e f g h " * 30  # ~960 chars: several turns fit one group
        turns = [_turn(words.strip(), seq=i) for i in range(3)]
        parts = split_to_budget(turns, [])
        assert sum(len(g) for g in parts) == 3
        # every group is within the budget ceiling
        for group in parts:
            rendered = sum(len(t.speaker) + len(t.text) + 2 for t in group)
            assert rendered <= 6144  # TOKEN_BUDGET_CHARS


class TestOptionCoercion:
    def test_float_rejects_bool_none_and_garbage(self) -> None:
        assert _float(True, 1.5) == 1.5
        assert _float(None, 1.5) == 1.5
        assert _float("nan", 2.0) == 0.0  # float("nan") parses; max(0.0, nan) keeps 0.0
        assert _float(-3, 0.0) == 0.0
        assert _float("2.5", 0.0) == 2.5
        assert _float("garbage", 1.0) == 1.0  # the ValueError fallthrough
        assert _float([1], 1.0) == 1.0  # non-scalar falls to the default

    def test_int_floors_every_type(self) -> None:
        assert _int(True, 4, 1) == 4
        assert _int(None, 4, 1) == 4
        assert _int(0.7, 4, 1) == 1
        assert _int("3", 4, 1) == 3
        assert _int("x", 4, 1) == 4  # the ValueError fallthrough
        assert _int(-2, 0, 1) == 1  # int branch floors too
        assert _int([], 2, 1) == 2  # non-scalar falls to the default

    def test_text_strips_or_drops(self) -> None:
        assert _text("  hi  ") == "hi"
        assert _text("   ") is None
        assert _text(5) is None

    def test_transcript_block_prefers_transcript_key(self) -> None:
        block = {"min_turns": 2}
        config = {"ingestion": {"transcript": block}}
        assert _transcript_block(config) is block
        legacy = {"ingestion": {"transcript_options": block}}
        assert _transcript_block(legacy) is block
        assert _transcript_block({"ingestion": "nope"}) == {}
        assert _transcript_block(None) == {}


class TestResolveOptions:
    def test_defaults_when_absent(self) -> None:
        from corpus_kb.ingestion.strategies.transcript_options import load_transcript_options

        assert load_transcript_options(None) == load_transcript_options({})
        defaults = load_transcript_options({"other": 1})
        assert defaults.merge_pause_seconds == 2.0
        assert defaults.context_headers is False

    def test_key_forms_and_type_edges(self) -> None:
        from dataclasses import replace

        from corpus_kb.ingestion.strategies.transcript_options import load_transcript_options

        config = {
            "ingestion": {
                "transcript": {
                    "context_headers": {"title": "  Clinic  ", "date": "2026-12-24"},
                    "min_words": "10",
                    "max_words": 4.9,
                    "turn_merge_pause_s": "1.5",
                    "overlap_turns": -3,
                }
            }
        }
        options = load_transcript_options(config)
        assert options.context_headers is True
        assert options.context_title == "Clinic"
        assert options.context_date == "2026-12-24"
        assert options.window_min_words == 10
        assert options.window_max_words == 10  # floored up to min_words
        assert options.window_overlap == 0  # floored at 0
        assert options.merge_pause_seconds == 1.5
        # legacy alias keys reach the same values; a bare string header count works
        legacy = {
            "ingestion": {
                "transcript_options": {
                    "context_header": True,
                    "title": "T",
                    "date": "D",
                }
            }
        }
        legacy_options = load_transcript_options(legacy)
        assert legacy_options.context_headers is True
        assert legacy_options.context_title == "T"
        assert legacy_options.context_date == "D"
        # frozen dataclass: replace() keeps the contract
        bumped = replace(options, window_min_words=5)
        assert bumped.window_min_words == 5


class TestWindowHelpers:
    def test_context_header_falls_back_to_path_and_turn_speakers(self) -> None:
        from corpus_kb.ingestion.strategies.transcript_options import TranscriptOptions

        header = resolve_context_header(
            None,
            None,
            None,
            [_turn("hi", seq=0, speaker="Bea")],
            "/tmp/Clinic_2_Intake.json",
            TranscriptOptions(),
        )
        assert "Title: Clinic 2 Intake" in header
        assert "Speakers: Bea" in header
        # parsed values win over the path and turn-derived fallbacks
        header2 = resolve_context_header(
            "T", "2026-01-02", ["Al"], [_turn("x")], "/p/other.json", TranscriptOptions()
        )
        assert header2.startswith("Title: T")
        assert "Date: 2026-01-02" in header2
        assert "Speakers: Al" in header2

    def test_title_from_path_edges(self) -> None:
        assert _title_from_path("") is None
        assert _title_from_path("  ") is None
        assert _title_from_path("/x/a-b_c.mp3") == "a b c"

    def test_unique_speakers_keeps_order_and_drops_empty(self) -> None:
        assert _unique_speakers(
            [_turn("a", speaker="B"), _turn("b", speaker="B"), _turn("c", speaker="")]
        ) == ["B"]

    def test_copy_turn_keeps_char_span(self) -> None:
        turn = _turn("hello there", seq=4)
        turn.start_char = 3  # type: ignore[attr-defined]
        turn.end_char = 14  # type: ignore[attr-defined]
        copy = _copy_turn(turn, seq=9)
        assert copy.seq == 9
        assert copy.start_char == 3 and copy.end_char == 14  # type: ignore[attr-defined]


class TestPackWindows:
    def test_small_turn_sets_get_one_window(self) -> None:
        from corpus_kb.ingestion.strategies.transcript_options import TranscriptOptions
        from corpus_kb.ingestion.strategies.transcript_windows import pack_window_ranges

        turns = [_turn("short text", seq=i) for i in range(3)]
        assert pack_window_ranges(turns, TranscriptOptions()) == [(0, 3)]

    def test_tail_rebalance_merges_or_reslices_to_min_words(self) -> None:
        from dataclasses import replace

        from corpus_kb.ingestion.strategies.transcript_options import TranscriptOptions
        from corpus_kb.ingestion.strategies.transcript_windows import pack_window_ranges

        # uniform one-word turns under a 3-word budget: (0,3)(3,6)(6,9) then a
        # one-word tail (9,10), which sits below min_words=2 and forces the
        # rebalance merge/reslice loop to run before packing settles.
        words = [_turn("x", seq=i) for i in range(10)]
        options = replace(
            TranscriptOptions(), window_min_words=2, window_max_words=3, window_overlap=0
        )
        windows = pack_window_ranges(words, options)
        assert windows[0][0] == 0 and windows[-1][1] == 10
        assert len(windows) >= 2
        for span in windows:
            assert span[0] < span[1]
            assert span[1] - span[0] <= 3
        # a 7-turn variant leaves an unrecoverable one-word tail: reslice
        # fails to satisfy the bounds and the loop breaks without merging
        words7 = [_turn("x", seq=i) for i in range(7)]
        windows7 = pack_window_ranges(words7, options)
        assert windows7[-1][1] == 7

    def test_rebalance_merge_and_reslice_paths_run(self) -> None:
        from dataclasses import replace

        from corpus_kb.ingestion.strategies.transcript_options import TranscriptOptions
        from corpus_kb.ingestion.strategies.transcript_windows import pack_window_ranges

        # counts [4,4,3,1] under max 4: the greedy tail is a lone 1-word turn
        # (below min 2) and the merge branch folds it into the previous
        # window because 3+1 stays within max.
        def turn(seq: int, words_n: int, tail: bool = False) -> TurnSpec:
            text = "" if tail else " ".join(f"w{words_n}{j}" for j in range(max(0, words_n - 1)))
            return TurnSpec(seq=seq, speaker="A", text=text)

        opts = replace(
            TranscriptOptions(), window_min_words=2, window_max_words=4, window_overlap=0
        )
        # speaker "A" adds one word per render: counts = [4,4,3,1]
        turns = [turn(0, 4), turn(1, 4), turn(2, 3), turn(3, 1, tail=True)]
        merged = pack_window_ranges(turns, opts)
        assert merged[-1][1] == 4
        assert merged[-2] == (1, 2)  # the tail folded into (2, 4)
        # counts [4,4,4,1]: merge would exceed max 4, the reslice scan finds
        # no boundary pair that satisfies both windows and breaks honestly.
        turns_reslice = [turn(0, 4), turn(1, 4), turn(2, 4), turn(3, 1, tail=True)]
        windows4 = pack_window_ranges(turns_reslice, opts)
        assert windows4[-1][1] == 4

    def test_header_words_shrink_the_budget(self) -> None:
        from dataclasses import replace

        from corpus_kb.ingestion.strategies.transcript_options import TranscriptOptions
        from corpus_kb.ingestion.strategies.transcript_windows import pack_window_ranges

        turns = [_turn("one two three four five six", seq=0), _turn("a b c", seq=1)]
        # combined 11 words under a 20 budget: one window
        one_window = pack_window_ranges(
            turns,
            replace(TranscriptOptions(), window_min_words=1, window_max_words=20),
            header_words=0,
        )
        assert one_window == [(0, 2)]
        # header budget 19 shrinks the effective max to 1 word: forced splits
        split = pack_window_ranges(
            turns,
            replace(TranscriptOptions(), window_min_words=1, window_max_words=20),
            header_words=19,
        )
        assert len(split) >= 2  # budget shrank below one turn's width


class TestJsonTranscriptEdges:
    def test_time_parsing_formats(self) -> None:
        assert _parse_time("1:02:03.25", "start") == 3723.25
        assert _parse_time("02:10", "end") == 130.0
        assert _parse_time(90, "start") == 90.0
        assert _parse_time(9000, "start_time_ms") == 9.0
        assert _parse_time("garbage", "start") is None
        assert _parse_time(None, "start") is None
        assert _segment_time({"start_ms": 1500}, ("start",)) == 1.5
        assert _segment_time({"nope": 1}, ("start",)) is None

    def test_segment_text_from_words_arrays(self) -> None:
        assert _segment_text({"words": ["hello", "there"]}) == "hello there"
        assert _segment_text({"words": [{"word": "hi"}, {"word": "there"}, 5]}) == "hi there"
        assert _segment_text({"text": "a  b"}) == "a b"
        assert _segment_text({}) == ""

    def test_speaker_map_shapes(self) -> None:
        mapping, declared = _speaker_map({"speakers": [{"speaker_id": 1, "speaker_name": "Ann"}]})
        assert mapping == {"1": "Ann"} and declared == ["Ann"]
        mapping2, declared2 = _speaker_map({"speakers": {"7": "Bea"}})
        assert mapping2 == {"7": "Bea"} and declared2 == ["Bea"]
        mapping3, declared3 = _speaker_map({"speakers": ["Cal ", "  "]})
        assert mapping3 == {} and declared3 == ["Cal"]
        _map4, declared4 = _speaker_map({"speakers": 42})
        assert declared4 is None

    def test_segment_speaker_resolves_and_labels(self) -> None:
        assert _segment_speaker({"actor": {"name": "Dee"}}, {}) == "Dee"
        assert _segment_speaker({"speaker": " 3 "}, {"3": "Eli"}) == "Eli"
        assert _segment_speaker({"speaker": ""}, {}) == "unknown"
        assert _segment_speaker({}, {}) == "unknown"

    def test_find_segments_walks_and_bails_on_untyped(self) -> None:
        segs = [{"text": "hi"}]
        assert _find_segments({"items": segs}) is segs
        assert _find_segments({"meta": {"inner": {"events": segs}}}) is segs
        assert _find_segments({"items": ["not", "dicts"]}) == []
        assert _find_segments("not a dict") == []
        assert _find_segments({"items": []}) == []

    def test_top_level_list_and_asr_metadata(self) -> None:
        parsed = parse_json_transcript(json.dumps([{"speaker": "A", "text": "hello"}]))
        assert parsed.turns[0].speaker == "A"
        raw = json.dumps(
            {
                "title": "  Deep Clean  ",
                "speakers": {"9": "Fig"},
                "items": [
                    {
                        "speaker_id": "9",
                        "text": " hi  there ",
                        "start_time_ms": 500,
                        "avg_logprob": "-0.3",
                        "words": [{"word": "hi", "p": 1}],
                    }
                ],
            }
        )
        parsed2 = parse_json_transcript(raw)
        assert parsed2.title == "Deep Clean"
        assert parsed2.speakers == ["Fig"]
        assert parsed2.turns[0].speaker == "Fig"
        assert parsed2.turns[0].text == "hi there"
        assert parsed2.turns[0].t_start == 0.5
        assert parsed2.turn_metadata[0]["avg_logprob"] == -0.3
        assert parsed2.turn_metadata[0]["words"] == [{"word": "hi", "p": 1}]

    def test_json_safe_passthroughs(self) -> None:
        assert _json_safe(None) is None
        assert _json_safe({"b": [1, "x"]}) == {"b": [1, "x"]}
        # tuples are not json-native: stringified like any other scalar
        assert _json_safe((1,)) == "(1,)"
